import datetime as dt

import pytest

from src.db import connect, initialize
from src.generate_data import AMBIGUOUS_NOTES, NON_EVENT_NOTES, NOTE_TEMPLATES, S3_NOTE
from src.interpreter import (MOCK_LABEL, MOCK_VERSION, MockInterpreter, ServiceUnavailable,
                             interpret_note, interpret_pending, label)
from src.notes import NO_EVENT, InvalidInterpretation, validate_interpretation
from tests.risk_data import CONFIG

MONDAY = dt.date(2026, 11, 16)
MOCK = MockInterpreter()


def d(offset, start=MONDAY):
    return start + dt.timedelta(days=offset)


def ask(text, today=MONDAY):
    return MOCK.interpret(text, today)


# ----------------------------------------------------------------------- the mock
def test_the_mock_is_labeled_and_versioned():
    assert (MOCK.version, MOCK.label()) == (MOCK_VERSION, MOCK_LABEL) == ("mock-rules-1", "Mock interpreter")
    assert label("mock-rules-1") == "Mock interpreter"
    assert label("claude-opus-5-5") == "claude-opus-5-5"


@pytest.mark.parametrize("event_type", sorted(NOTE_TEMPLATES))
@pytest.mark.parametrize("weekday", ["Tuesday", "Friday", "Saturday"])
def test_every_generator_wording_of_an_event_gets_its_type_and_day(event_type, weekday):
    for template in NOTE_TEMPLATES[event_type]:
        answer = ask(template.format(day=weekday))
        number = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
                  "Sunday").index(weekday)
        assert answer["event_type"] == event_type, template
        assert answer["start_date"] == answer["end_date"] == d(number).isoformat(), template
        assert validate_interpretation(answer, MONDAY, CONFIG).is_event


def test_the_s3_note_is_a_home_game_on_friday():
    answer = ask(S3_NOTE)
    assert (answer["event_type"], answer["start_date"]) == ("home_game", "2026-11-20")


@pytest.mark.parametrize("text", NON_EVENT_NOTES + AMBIGUOUS_NOTES)
def test_non_events_and_ambiguous_notes_are_no_event(text):
    answer = ask(text)
    assert answer["event_type"] == NO_EVENT and answer["rationale"]
    assert validate_interpretation(answer, MONDAY, CONFIG).event_type == NO_EVENT


@pytest.mark.parametrize("text, today, first, last", [
    ("Home game Friday.", d(0), d(4), d(4)),
    ("Home game Friday.", d(4), d(4), d(4)),                    # on Friday: today
    ("Home game Friday.", d(5), d(11), d(11)),                  # on Saturday: next Friday
    ("Festival tomorrow.", d(2), d(3), d(3)),
    ("Promo tonight.", d(2), d(2), d(2)),
    ("Festival this weekend.", d(2), d(5), d(6)),               # from Wednesday: Sat and Sun
    ("Festival this weekend.", d(5), d(5), d(6)),               # on Saturday
    ("Festival this weekend.", d(6), d(6), d(6)),               # on Sunday: today only
    ("Sale Friday and Saturday.", d(0), d(4), d(5)),
])
def test_the_mock_resolves_days_from_the_date_of_the_note(text, today, first, last):
    answer = ask(text, today)
    assert (answer["start_date"], answer["end_date"]) == (first.isoformat(), last.isoformat())


@pytest.mark.parametrize("text, first, last", [
    ("Home game. (event date: 2026-11-20)", d(4), d(4)),
    ("Festival downtown (event dates: 2026-11-21 to 2026-11-23)", d(5), d(7)),
    ("Home game Friday. (event date: 2026-11-18)", d(2), d(2)),            # the picked day beats "Friday"
    ("Promo on sliced meats (event date: 2026-11-17) and again 2026-11-19", d(1), d(3)),
])
def test_a_date_written_year_month_day_is_used_exactly_as_written(text, first, last):
    answer = ask(text)
    assert (answer["start_date"], answer["end_date"]) == (first.isoformat(), last.isoformat())
    assert validate_interpretation(answer, MONDAY, CONFIG).is_event


def test_an_impossible_or_embedded_date_is_not_taken_as_a_day():
    assert ask("Home game (event date: 2026-02-31)")["event_type"] == NO_EVENT     # no real day
    assert ask("Home game, order 12026-11-200")["event_type"] == NO_EVENT          # not a date
    assert ask("Home game on 2026-02-31 and Friday")["start_date"] == d(4).isoformat()   # falls back


def test_a_date_outside_the_allowed_window_is_refused_by_the_contract_not_the_mock():
    answer = ask("Home game (event date: 2026-12-30)")
    assert answer["start_date"] == "2026-12-30"
    with pytest.raises(InvalidInterpretation, match="outside 2026-11-15 to 2026-11-30"):
        validate_interpretation(answer, MONDAY, CONFIG)


@pytest.mark.parametrize("text", [
    "Big home game last Saturday.",            # already happened
    "Town festival, date to be announced.",    # no day
    "Festival next month.",                    # no day it can place
    "Sale Friday, maybe.",                     # uncertain
])
def test_the_mock_declines_notes_it_cannot_place(text):
    assert ask(text)["event_type"] == NO_EVENT


@pytest.mark.parametrize("marker", ["might", "maybe", "may", "could", "not sure",
                                    "someone said", "heard", "sometime", "no dates"])
def test_each_uncertainty_marker_on_its_own_keeps_a_note_out_of_the_forecast(marker):
    assert ask("Sale on party trays Friday.")["event_type"] == "promotion"       # a real event
    assert ask(f"Sale on party trays Friday, {marker}.")["event_type"] == NO_EVENT


def test_a_storm_beats_a_game_when_a_note_mentions_both():
    assert ask("Storm Friday, game might be cancelled.")["event_type"] == NO_EVENT   # uncertain
    assert ask("Storm forecast Friday during the game.")["event_type"] == "severe_weather"


def test_every_answer_the_mock_gives_meets_the_contract_on_every_weekday():
    for offset in range(7):
        today = d(offset)
        for event_type in NOTE_TEMPLATES:
            for template in NOTE_TEMPLATES[event_type]:
                for weekday in ("Monday", "Wednesday", "Sunday"):
                    validate_interpretation(ask(template.format(day=weekday), today), today, CONFIG)


# ---------------------------------------------------------------- retry and outcome
class Scripted:
    """An interpreter that returns scripted answers (or raises scripted errors) in order."""
    version = "scripted-1"

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def interpret(self, note_text, today):
        self.calls.append((note_text, today))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


VALID = dict(event_type="home_game", start_date="2026-11-20", end_date="2026-11-20",
             direction="higher", magnitude="moderate", rationale="A home game.")
INVALID = dict(VALID, magnitude="huge")


def test_a_valid_first_answer_is_used():
    scripted = Scripted(VALID)
    outcome = interpret_note(scripted, "Game Friday.", MONDAY, CONFIG)
    assert outcome.interpretation.event_type == "home_game" and outcome.attempts == 1
    assert len(scripted.calls) == 1


def test_an_invalid_answer_gets_one_retry_and_a_valid_second_answer_is_used():
    scripted = Scripted(INVALID, VALID)
    outcome = interpret_note(scripted, "Game Friday.", MONDAY, CONFIG)
    assert outcome.interpretation is not None and outcome.attempts == 2
    assert len(scripted.calls) == 2


def test_two_invalid_answers_give_no_interpretation_and_the_reason():
    scripted = Scripted(INVALID, INVALID, VALID)
    outcome = interpret_note(scripted, "Game Friday.", MONDAY, CONFIG)
    assert outcome.interpretation is None and "magnitude" in outcome.reason
    assert len(scripted.calls) == 2                    # never a third try


def test_an_answer_that_cannot_be_read_counts_as_invalid():
    scripted = Scripted(InvalidInterpretation("the reply was not JSON"), VALID)
    assert interpret_note(scripted, "x", MONDAY, CONFIG).attempts == 2


def test_an_unavailable_service_is_not_retried_as_if_the_answer_were_invalid():
    scripted = Scripted(ServiceUnavailable("connection refused"), VALID)
    outcome = interpret_note(scripted, "x", MONDAY, CONFIG)
    assert outcome.interpretation is None and outcome.unavailable == "connection refused"
    assert len(scripted.calls) == 1


# ------------------------------------------------------------------- the pending loop
def make_db(tmp_path, notes):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.executemany("INSERT INTO note (note_id, note_date, note_text, source_file_id) "
                               "VALUES (?, ?, ?, 1)", notes)
    return connection


def rows(connection, sql):
    return connection.execute(sql).fetchall()


def test_pending_notes_become_candidates_no_events_or_rewrite_requests(tmp_path):
    connection = make_db(tmp_path, [("N1", "2026-11-16", "Home game Friday."),
                                    ("N2", "2026-11-16", "Back door sticky, maintenance called."),
                                    ("N3", "2026-11-16", "Storm Friday.")])
    counts = interpret_pending(connection, MOCK, CONFIG)
    assert counts == dict(interpreted=2, no_event=1, needs_rewrite=0, unavailable=0)
    assert rows(connection, "SELECT note_id, status, interpreter_version FROM note ORDER BY note_id") == [
        ("N1", "interpreted", "mock-rules-1"), ("N2", "no_event", "mock-rules-1"),
        ("N3", "interpreted", "mock-rules-1")]
    assert rows(connection, "SELECT note_id, event_type, status FROM event_candidate ORDER BY id") == [
        ("N1", "home_game", "proposed"), ("N3", "severe_weather", "proposed")]
    assert rows(connection, "SELECT COUNT(*) FROM exception") == [(0,)]


def test_each_note_is_interpreted_as_of_its_own_date(tmp_path):
    connection = make_db(tmp_path, [("N1", "2026-11-17", "Home game Friday."),
                                    ("N2", "2026-11-16", "Home game Friday.")])
    scripted = Scripted(VALID, dict(VALID, start_date="2026-11-20", end_date="2026-11-20"))
    interpret_pending(connection, scripted, CONFIG)
    assert [today for _, today in scripted.calls] == [dt.date(2026, 11, 16), dt.date(2026, 11, 17)]


def test_two_invalid_answers_ask_for_a_rewrite_and_queue_an_exception(tmp_path):
    connection = make_db(tmp_path, [("N1", "2026-11-16", "Game Friday.")])
    counts = interpret_pending(connection, Scripted(INVALID, INVALID), CONFIG)
    assert counts["needs_rewrite"] == 1
    assert rows(connection, "SELECT status FROM note") == [("needs_rewrite",)]
    assert rows(connection, "SELECT COUNT(*) FROM event_candidate") == [(0,)]
    ((kind, ref, reason),) = rows(connection, "SELECT type, record_ref, reason FROM exception")
    assert (kind, ref) == ("interpreter_invalid", "N1")
    assert "no valid answer after one retry" in reason and "rewrite" in reason


def test_an_unavailable_service_leaves_notes_pending_and_stops_the_run(tmp_path):
    connection = make_db(tmp_path, [("N1", "2026-11-16", "Game Friday."),
                                    ("N2", "2026-11-17", "Storm Friday.")])
    scripted = Scripted(ServiceUnavailable("timeout"), VALID)
    counts = interpret_pending(connection, scripted, CONFIG)
    assert counts["unavailable"] == 1 and len(scripted.calls) == 1        # did not hammer on
    assert rows(connection, "SELECT note_id, status FROM note ORDER BY note_id") == [
        ("N1", "pending"), ("N2", "pending")]
    assert rows(connection, "SELECT type, record_ref FROM exception") == [
        ("interpreter_unavailable", "N1")]


def test_pending_notes_are_picked_up_on_the_next_run_without_repeating_the_exception(tmp_path):
    connection = make_db(tmp_path, [("N1", "2026-11-16", "Home game Friday.")])
    interpret_pending(connection, Scripted(ServiceUnavailable("down")), CONFIG)
    interpret_pending(connection, Scripted(ServiceUnavailable("still down")), CONFIG)
    assert rows(connection, "SELECT COUNT(*) FROM exception") == [(1,)]
    counts = interpret_pending(connection, MOCK, CONFIG)                   # the service is back
    assert counts["interpreted"] == 1
    assert rows(connection, "SELECT status FROM note") == [("interpreted",)]


def test_a_note_already_interpreted_is_not_asked_again(tmp_path):
    connection = make_db(tmp_path, [("N1", "2026-11-16", "Home game Friday.")])
    interpret_pending(connection, MOCK, CONFIG)
    scripted = Scripted()
    assert interpret_pending(connection, scripted, CONFIG) == dict(
        interpreted=0, no_event=0, needs_rewrite=0, unavailable=0)
    assert scripted.calls == []
