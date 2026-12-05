import csv
import datetime as dt
import json
import sqlite3

import pytest

from src.db import connect, initialize
from src.ingest import FEEDS, load_all, load_feed
from src.notes import (GateError, InvalidInterpretation, Interpretation, confirm,
                       confirm_all_synthetic, confirmed_events,
                       edit, mark_needs_rewrite, pending_notes, propose, reject,
                       validate_interpretation)
from tests.risk_data import CONFIG

NOTES_FEED = next(feed for feed in FEEDS if feed.name == "notes")
TODAY = dt.date(2026, 11, 16)                       # a Monday


def d(offset):
    return TODAY + dt.timedelta(days=offset)


def write_notes(folder, rows, header=("note_id", "note_date", "note_text")):
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "notes.csv", "w", newline="", encoding="utf-8") as notes_file:
        writer = csv.writer(notes_file)
        writer.writerow(header)
        writer.writerows(rows)


def make_db(tmp_path):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    return connection


def rows(connection, sql, args=()):
    return connection.execute(sql, args).fetchall()


# --------------------------------------------------------------------- the feed
def test_notes_load_as_pending(tmp_path):
    connection = make_db(tmp_path)
    write_notes(tmp_path / "feeds", [["N1", "2026-11-16", "Home game Friday."],
                                     ["N2", "2026-11-17", "Back door sticky."]])
    summary = load_feed(connection, tmp_path / "feeds", NOTES_FEED)
    assert (summary["status"], summary["rows_loaded"]) == ("loaded", 2)
    assert rows(connection, "SELECT note_id, status, rationale FROM note ORDER BY note_id") == [
        ("N1", "pending", None), ("N2", "pending", None)]


def test_a_bad_note_row_goes_to_the_exception_queue_and_the_rest_loads(tmp_path):
    connection = make_db(tmp_path)
    write_notes(tmp_path / "feeds", [["N1", "2026-11-16", "   "],            # blank text
                                     ["N2", "2026-13-45", "Festival Sunday."],   # bad date
                                     ["", "2026-11-16", "No id."],               # no id
                                     ["N4", "2026-11-16", "x" * 1001],           # too long
                                     ["N5", "2026-11-16", "Ice warning Monday."]])
    summary = load_feed(connection, tmp_path / "feeds", NOTES_FEED)
    assert (summary["rows_loaded"], summary["rows_rejected"]) == (1, 4)
    assert rows(connection, "SELECT note_id FROM note") == [("N5",)]
    reasons = [reason for (reason,) in rows(connection, "SELECT reason FROM exception ORDER BY id")]
    assert any("note_text is blank" in reason for reason in reasons)
    assert any("note_date is not a valid" in reason for reason in reasons)
    assert any("note_id is blank" in reason for reason in reasons)
    assert any("longer than 1000" in reason for reason in reasons)


def test_loading_the_same_notes_file_again_is_skipped(tmp_path):
    connection = make_db(tmp_path)
    write_notes(tmp_path / "feeds", [["N1", "2026-11-16", "Home game Friday."]])
    load_feed(connection, tmp_path / "feeds", NOTES_FEED)
    assert load_feed(connection, tmp_path / "feeds", NOTES_FEED)["status"] == "skipped"
    assert rows(connection, "SELECT COUNT(*) FROM note") == [(1,)]


def test_a_note_id_reused_with_different_text_keeps_the_original_and_raises_a_conflict(tmp_path):
    connection = make_db(tmp_path)
    write_notes(tmp_path / "feeds", [["N1", "2026-11-16", "Home game Friday."]])
    load_feed(connection, tmp_path / "feeds", NOTES_FEED)
    write_notes(tmp_path / "feeds", [["N1", "2026-11-16", "Festival Sunday."]])
    summary = load_feed(connection, tmp_path / "feeds", NOTES_FEED)
    assert summary["rows_conflict"] == 1
    assert rows(connection, "SELECT note_text FROM note") == [("Home game Friday.",)]
    assert rows(connection, "SELECT type FROM exception") == [("conflict",)]


def test_a_missing_notes_file_is_normal_and_raises_no_exception(tmp_path):
    connection = make_db(tmp_path)
    (tmp_path / "feeds").mkdir()
    assert load_feed(connection, tmp_path / "feeds", NOTES_FEED) == {"status": "absent"}
    assert rows(connection, "SELECT COUNT(*) FROM exception") == [(0,)]


def test_load_all_does_not_reject_a_missing_notes_file(tmp_path):
    (tmp_path / "feeds").mkdir()
    summary = load_all(tmp_path / "feeds", tmp_path / "test.db")
    assert summary["notes"] == {"status": "absent"}
    assert summary["items"]["status"] == "rejected"          # the required feeds still are


def test_a_notes_file_without_a_required_column_is_rejected(tmp_path):
    connection = make_db(tmp_path)
    write_notes(tmp_path / "feeds", [["N1", "Home game Friday."]], header=("note_id", "note_text"))
    summary = load_feed(connection, tmp_path / "feeds", NOTES_FEED)
    assert summary["status"] == "rejected" and "note_date" in summary["reason"]


# ----------------------------------------------------------------- the contract
def good(**changes):
    answer = dict(event_type="home_game", start_date="2026-11-20", end_date="2026-11-20",
                  direction="higher", magnitude="moderate", rationale="A home game draws a crowd.")
    answer.update(changes)
    return answer


def test_a_valid_answer_is_accepted():
    result = validate_interpretation(good(), TODAY, CONFIG)
    assert result == Interpretation("home_game", dt.date(2026, 11, 20), dt.date(2026, 11, 20),
                                    "higher", "moderate", "A home game draws a crowd.")
    assert result.is_event


def test_no_event_needs_only_a_rationale():
    result = validate_interpretation({"event_type": "no_event", "rationale": "Maintenance note."},
                                     TODAY, CONFIG)
    assert not result.is_event and result.start_date is None and result.direction is None


@pytest.mark.parametrize("answer, reason", [
    ("not a dict", "not a JSON object"),
    (good(event_type="concert"), "event_type"),
    (good(event_type=None), "event_type"),
    (good(direction="up"), "direction"),
    (good(magnitude="huge"), "magnitude"),
    (good(rationale=""), "rationale is missing"),
    (good(rationale="x" * 201), "at most 200"),
    (good(start_date="soon"), "start_date is not a valid"),
    (good(start_date=20261120), "start_date must be"),
    (good(start_date="2026-11-21", end_date="2026-11-20"), "is after end_date"),
    (good(start_date="2026-11-14", end_date="2026-11-14"), "outside"),     # two days ago
    (good(start_date="2026-12-01", end_date="2026-12-01"), "outside"),     # 15 days ahead
    (good(start_date="2026-11-20", end_date="2026-12-01"), "outside"),
])
def test_each_rule_of_the_contract_is_enforced(answer, reason):
    with pytest.raises(InvalidInterpretation, match=reason):
        validate_interpretation(answer, TODAY, CONFIG)


@pytest.mark.parametrize("start, end", [("2026-11-15", "2026-11-15"),       # yesterday
                                        ("2026-11-30", "2026-11-30")])      # 14 days ahead
def test_the_edges_of_the_date_window_are_allowed(start, end):
    assert validate_interpretation(good(start_date=start, end_date=end), TODAY, CONFIG)


def test_a_rationale_of_exactly_200_characters_is_allowed():
    assert validate_interpretation(good(rationale="x" * 200), TODAY, CONFIG)


# ---------------------------------------------------------------- the lifecycle
def add_note(connection, note_id="N1", note_date="2026-11-16", text="Home game Friday."):
    with connection:
        connection.execute("INSERT OR IGNORE INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO note (note_id, note_date, note_text, source_file_id) "
                           "VALUES (?, ?, ?, 1)", (note_id, note_date, text))


def home_game():
    return validate_interpretation(good(), TODAY, CONFIG)


def test_an_event_becomes_a_proposed_candidate_and_the_note_is_interpreted(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection)
    candidate_id = propose(connection, "N1", home_game(), "mock-rules-1")
    assert rows(connection, "SELECT status, interpreter_version FROM note") == [
        ("interpreted", "mock-rules-1")]
    assert rows(connection, "SELECT id, note_id, event_type, start_date, direction, magnitude, "
                            "status, decided_by, decided_at FROM event_candidate") == [
        (candidate_id, "N1", "home_game", "2026-11-20", "higher", "moderate", "proposed", None, None)]
    assert json.loads(rows(connection, "SELECT proposed_json FROM event_candidate")[0][0])[
        "event_type"] == "home_game"
    assert pending_notes(connection) == []


def test_no_event_marks_the_note_and_creates_no_candidate(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection, text="Back door sticky.")
    answer = validate_interpretation({"event_type": "no_event", "rationale": "Maintenance."},
                                     TODAY, CONFIG)
    assert propose(connection, "N1", answer, "mock-rules-1") is None
    assert rows(connection, "SELECT status, rationale FROM note") == [("no_event", "Maintenance.")]
    assert rows(connection, "SELECT COUNT(*) FROM event_candidate") == [(0,)]


def test_a_note_can_be_marked_as_needing_a_rewrite(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection)
    mark_needs_rewrite(connection, "N1", "no valid answer after one retry", "mock-rules-1")
    assert rows(connection, "SELECT status, rationale FROM note") == [
        ("needs_rewrite", "no valid answer after one retry")]
    assert pending_notes(connection) == []


def test_only_a_pending_note_can_be_proposed_for(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection)
    propose(connection, "N1", home_game(), "mock-rules-1")
    with pytest.raises(ValueError, match="not pending"):
        propose(connection, "N1", home_game(), "mock-rules-1")
    with pytest.raises(ValueError, match="no such note"):
        propose(connection, "N9", home_game(), "mock-rules-1")


def test_pending_notes_come_back_oldest_first(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection, "N2", "2026-11-17", "b")
    add_note(connection, "N1", "2026-11-17", "a")
    add_note(connection, "N3", "2026-11-16", "c")
    assert [note.note_id for note in pending_notes(connection)] == ["N3", "N1", "N2"]


# --------------------------------------------------------------------- the gate
def proposed(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection)
    return connection, propose(connection, "N1", home_game(), "mock-rules-1")


def test_a_proposed_candidate_is_not_a_confirmed_event(tmp_path):
    connection, _ = proposed(tmp_path)
    assert confirmed_events(connection, d(30)) == []


def test_confirming_makes_it_available_to_the_forecast(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    confirm(connection, candidate_id, "Dana", decided_at="2026-11-16T09:00:00+00:00")
    (event,) = confirmed_events(connection, d(0))
    assert (event.event_type, event.start_date, event.direction, event.magnitude) == (
        "home_game", dt.date(2026, 11, 20), "higher", "moderate")
    assert (event.decided_on, event.edited) == (dt.date(2026, 11, 16), False)
    assert rows(connection, "SELECT status, decided_by FROM event_candidate") == [
        ("confirmed", "Dana")]


def test_a_rejected_candidate_never_becomes_a_confirmed_event(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    reject(connection, candidate_id, "Dana")
    assert confirmed_events(connection, d(30)) == []
    assert rows(connection, "SELECT status FROM event_candidate") == [("rejected",)]


def test_a_decision_made_after_the_date_in_question_is_not_known_then(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    confirm(connection, candidate_id, "Dana", decided_at="2026-11-18T09:00:00+00:00")
    assert confirmed_events(connection, dt.date(2026, 11, 17)) == []
    assert len(confirmed_events(connection, dt.date(2026, 11, 18))) == 1


def test_an_edit_uses_the_edited_values_and_keeps_the_original_proposal(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    edit(connection, candidate_id, "Dana",
         {"magnitude": "large", "end_date": dt.date(2026, 11, 21)}, TODAY, CONFIG,
         decided_at="2026-11-16T09:00:00+00:00")
    (event,) = confirmed_events(connection, d(0))
    assert (event.magnitude, event.end_date, event.edited) == ("large", dt.date(2026, 11, 21), True)
    original = json.loads(rows(connection, "SELECT proposed_json FROM event_candidate")[0][0])
    assert (original["magnitude"], original["end_date"]) == ("moderate", "2026-11-20")
    assert rows(connection, "SELECT status FROM event_candidate") == [("edited",)]


def test_an_edit_must_meet_the_same_contract(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    with pytest.raises(InvalidInterpretation, match="outside"):
        edit(connection, candidate_id, "Dana", {"end_date": dt.date(2027, 1, 1)}, TODAY, CONFIG)
    with pytest.raises(InvalidInterpretation, match="no_event"):
        edit(connection, candidate_id, "Dana", {"event_type": "no_event"}, TODAY, CONFIG)
    with pytest.raises(ValueError, match="cannot edit"):
        edit(connection, candidate_id, "Dana", {"status": "confirmed"}, TODAY, CONFIG)
    assert rows(connection, "SELECT status FROM event_candidate") == [("proposed",)]


def test_a_candidate_can_be_decided_only_once(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    confirm(connection, candidate_id, "Dana")
    for action in (lambda: confirm(connection, candidate_id, "Dana"),
                   lambda: reject(connection, candidate_id, "Dana"),
                   lambda: edit(connection, candidate_id, "Dana", {"magnitude": "small"}, TODAY, CONFIG)):
        with pytest.raises(GateError, match="already confirmed"):
            action()
    assert rows(connection, "SELECT status FROM event_candidate") == [("confirmed",)]


def test_a_decision_needs_a_name_and_a_real_candidate(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    for name in ("", "   ", None):
        with pytest.raises(GateError, match="name"):
            confirm(connection, candidate_id, name)
    with pytest.raises(GateError, match="no such candidate"):
        confirm(connection, 999, "Dana")
    assert rows(connection, "SELECT status FROM event_candidate") == [("proposed",)]


def test_synthetic_history_is_confirmed_as_synthetic_backfill_on_each_notes_own_date(tmp_path):
    connection = make_db(tmp_path)
    add_note(connection, "N1", "2026-11-16", "Home game Friday.")
    add_note(connection, "N2", "2026-11-17", "Home game Friday.")
    first = propose(connection, "N1", home_game(), "mock-rules-1")
    propose(connection, "N2", home_game(), "mock-rules-1")
    reject(connection, first, "Dana")                               # already decided: left alone
    assert confirm_all_synthetic(connection) == 1
    assert rows(connection, "SELECT note_id, status, decided_by, decided_at FROM event_candidate "
                            "ORDER BY id") == [
        ("N1", "rejected", "Dana", rows(connection, "SELECT decided_at FROM event_candidate")[0][0]),
        ("N2", "confirmed", "synthetic backfill", "2026-11-17T09:00:00+00:00")]
    assert confirmed_events(connection, dt.date(2026, 11, 16)) == []        # not yet known
    assert len(confirmed_events(connection, dt.date(2026, 11, 17))) == 1
    assert confirm_all_synthetic(connection) == 0                           # nothing left


def test_the_database_itself_refuses_a_decision_without_a_decider(tmp_path):
    connection, candidate_id = proposed(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE event_candidate SET status = 'confirmed' WHERE id = ?",
                           (candidate_id,))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE event_candidate SET decided_by = 'Dana', "
                           "decided_at = 'now' WHERE id = ?", (candidate_id,))   # still proposed
