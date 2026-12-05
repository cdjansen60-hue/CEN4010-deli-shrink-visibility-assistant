import ast
import datetime as dt
import sqlite3
from pathlib import Path

import pytest

from src import review
from src.access import AccessConfig, AccessDenied, add_user, authenticate
from src.interpreter import MockInterpreter, ServiceUnavailable
from src.notes import confirmed_events
from src.review import (ACTION_KINDS, RefreshBusy, ReviewError, decide_event, record_action,
                        refresh, resolve_exception, retry_pending_notes, review_flag, submit_note)
from src.risk import run_risk
from tests.risk_data import AS_OF, CONFIG, day, make_store

ACCESS = AccessConfig("store-001", "deli")
PASSWORD = "correct horse battery"
DATA_DAY = day(56)                                   # the as-of date of make_store's run


@pytest.fixture
def store(tmp_path):
    connection = make_store(tmp_path)
    add_user(connection, "maria", "Maria Lopez", PASSWORD, "manager", "store-001", "deli")
    add_user(connection, "sam", "Sam Reed", PASSWORD, "staff", "store-001", "deli")
    run_risk(connection, CONFIG)
    return connection


def signed_in(connection, name):
    return authenticate(connection, ACCESS, name, PASSWORD)


@pytest.fixture
def manager(store):
    return signed_in(store, "maria")


@pytest.fixture
def staff(store):
    return signed_in(store, "sam")


def one(connection, sql, args=()):
    return connection.execute(sql, args).fetchone()


def audit_count(connection, action=None):
    if action:
        return one(connection, "SELECT COUNT(*) FROM audit_log WHERE action = ?", (action,))[0]
    return one(connection, "SELECT COUNT(*) FROM audit_log")[0]


def current_flag_id(connection):
    run_id = one(connection, "SELECT MAX(id) FROM run")[0]
    return one(connection, "SELECT id FROM flag WHERE run_id = ?", (run_id,))[0]


def snapshot(connection):
    """Everything an action must leave alone."""
    return [connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
            for table in ("lot", "sales_daily", "item", "forecast", "run")]


class FakeInterpreter:
    """Records exactly what it is asked, so a test can check what would leave the machine."""
    version = "fake-1"

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.asked = answer, error, []

    def interpret(self, text, today):
        self.asked.append((text, today))
        if self.error:
            raise self.error
        return self.answer

    def label(self):
        return self.version


HOME_GAME = dict(event_type="home_game", start_date=None, end_date=None, direction="higher",
                 magnitude="moderate", rationale="Home game Friday night.")


def home_game(start, end=None):
    return {**HOME_GAME, "start_date": start.isoformat(), "end_date": (end or start).isoformat()}


# ------------------------------------------------------------------ review (E7, NFR-9)
def test_reviewing_a_flag_stores_who_when_and_the_projection_and_is_audited(store, manager):
    flag_id = current_flag_id(store)
    assert review_flag(store, ACCESS, manager, flag_id, "reviewed", "Looked at the case.") == "reviewed"
    assert one(store, "SELECT line_id, reviewer, decision, reason, projected_unsold FROM review") \
        == ("S1", "maria", "reviewed", "Looked at the case.", pytest.approx(4.0))
    assert one(store, "SELECT decided_at FROM review")[0].startswith("20")
    assert one(store, "SELECT status FROM flag WHERE id = ?", (flag_id,))[0] == "reviewed"
    assert one(store, "SELECT username, target, outcome FROM audit_log WHERE action = 'flag_reviewed'") \
        == ("maria", f"flag {flag_id}, lot S1", "allowed")


def test_a_dismissal_needs_a_reason_and_nothing_is_written_without_one(store, manager):
    flag_id = current_flag_id(store)
    before = audit_count(store)
    for blank in ("", "   ", None):
        with pytest.raises(ReviewError, match="reason is required"):
            review_flag(store, ACCESS, manager, flag_id, "dismissed", blank)
    assert one(store, "SELECT COUNT(*) FROM review")[0] == 0
    assert one(store, "SELECT status FROM flag WHERE id = ?", (flag_id,))[0] == "open"
    assert audit_count(store) == before
    assert review_flag(store, ACCESS, manager, flag_id, "dismissed", "Already marked down by hand.") \
        == "dismissed"


def test_the_database_itself_refuses_a_dismissal_without_a_reason(store):
    flag_id = current_flag_id(store)
    with pytest.raises(sqlite3.IntegrityError):
        store.execute("INSERT INTO review (line_id, flag_id, reviewer, decision, reason, "
                      "projected_unsold, decided_at) VALUES ('S1', ?, 'x', 'dismissed', ' ', 1, 'now')",
                      (flag_id,))


def test_a_flag_can_be_reopened_and_a_repeat_decision_is_refused(store, manager):
    flag_id = current_flag_id(store)
    with pytest.raises(ReviewError, match="already open"):
        review_flag(store, ACCESS, manager, flag_id, "reopened")
    review_flag(store, ACCESS, manager, flag_id, "reviewed")
    with pytest.raises(ReviewError, match="already reviewed"):
        review_flag(store, ACCESS, manager, flag_id, "reviewed")
    assert review_flag(store, ACCESS, manager, flag_id, "dismissed", "Changed my mind.") == "dismissed"
    assert review_flag(store, ACCESS, manager, flag_id, "reopened") == "open"
    assert [row[0] for row in store.execute("SELECT decision FROM review ORDER BY id")] == [
        "reviewed", "dismissed", "reopened"]            # the history is kept


def test_an_unknown_decision_or_flag_is_refused(store, manager):
    with pytest.raises(ReviewError, match="decision is one of"):
        review_flag(store, ACCESS, manager, current_flag_id(store), "approved")
    with pytest.raises(ReviewError, match="No such flag"):
        review_flag(store, ACCESS, manager, 9999, "reviewed")


def test_the_status_follows_the_lot_into_the_next_run(store, manager):
    review_flag(store, ACCESS, manager, current_flag_id(store), "dismissed", "Not a problem.")
    run_risk(store, CONFIG)
    assert one(store, "SELECT status FROM flag WHERE id = ?", (current_flag_id(store),))[0] == "dismissed"
    review_flag(store, ACCESS, manager, current_flag_id(store), "reopened")
    run_risk(store, CONFIG)
    assert one(store, "SELECT status FROM flag WHERE id = ?", (current_flag_id(store),))[0] == "open"
    review_flag(store, ACCESS, manager, current_flag_id(store), "reviewed")
    run_risk(store, CONFIG)
    assert one(store, "SELECT status FROM flag WHERE id = ?", (current_flag_id(store),))[0] == "reviewed"


def test_a_new_flag_for_a_lot_nobody_decided_on_starts_open(store):
    assert one(store, "SELECT status FROM flag")[0] == "open"


def test_a_flag_from_an_older_run_cannot_be_changed(store, manager):
    old = current_flag_id(store)
    run_risk(store, CONFIG)
    with pytest.raises(ReviewError, match="older run"):
        review_flag(store, ACCESS, manager, old, "reviewed")
    with pytest.raises(ReviewError, match="older run"):
        record_action(store, ACCESS, manager, old, "order_reduced")


def test_a_failed_write_leaves_no_audit_row(store, manager):
    flag_id = current_flag_id(store)
    store.execute("DROP TABLE review")
    before = audit_count(store)
    with pytest.raises(sqlite3.OperationalError):
        review_flag(store, ACCESS, manager, flag_id, "reviewed")
    assert audit_count(store) == before                   # the change and its record go together


# ------------------------------------------------------------------ actions (FR-9, NFR-5)
def test_an_action_is_recorded_and_nothing_else_changes(store, manager):
    flag_id = current_flag_id(store)
    before = snapshot(store)
    record_action(store, ACCESS, manager, flag_id, "order_reduced", "Cut next Monday's order by 6 lb.")
    assert one(store, "SELECT line_id, kind, detail, recorded_by FROM flag_action") == (
        "S1", "order_reduced", "Cut next Monday's order by 6 lb.", "maria")
    assert snapshot(store) == before
    assert one(store, "SELECT status FROM flag WHERE id = ?", (flag_id,))[0] == "open"
    assert audit_count(store, "flag_action") == 1


def test_an_action_has_a_known_kind_and_other_needs_a_description(store, manager):
    flag_id = current_flag_id(store)
    for kind in ("markdown", "mark_down", "price_cut", "", None):
        with pytest.raises(ReviewError, match="action is one of"):
            record_action(store, ACCESS, manager, flag_id, kind, "x")
    with pytest.raises(ReviewError, match="description is required"):
        record_action(store, ACCESS, manager, flag_id, "other", " ")
    record_action(store, ACCESS, manager, flag_id, "rotation_tightened")        # detail optional
    assert one(store, "SELECT COUNT(*) FROM flag_action")[0] == 1
    assert not any("mark" in kind or "price" in kind for kind in ACTION_KINDS)   # never suggested


# ------------------------------------------------------------------ staff and strangers
def test_staff_cannot_change_anything_and_every_refusal_is_logged(store, staff):
    flag_id = current_flag_id(store)
    candidate_note = FakeInterpreter(answer=home_game(day(60)))
    before = snapshot(store) + [store.execute("SELECT * FROM note").fetchall()]
    attempts = [
        lambda: review_flag(store, ACCESS, staff, flag_id, "reviewed"),
        lambda: record_action(store, ACCESS, staff, flag_id, "order_reduced"),
        lambda: submit_note(store, ACCESS, staff, "Home game Friday.", candidate_note, CONFIG),
        lambda: decide_event(store, ACCESS, staff, 1, "confirm"),
        lambda: resolve_exception(store, ACCESS, staff, 1, "ok"),
        lambda: refresh(store, ACCESS, staff, CONFIG),
        lambda: retry_pending_notes(store, ACCESS, staff, candidate_note, CONFIG),
    ]
    for attempt in attempts:
        with pytest.raises(AccessDenied):
            attempt()
    assert one(store, "SELECT COUNT(*) FROM audit_log WHERE username = 'sam' AND outcome = 'denied'")[0] == 7
    assert snapshot(store) + [store.execute("SELECT * FROM note").fetchall()] == before
    assert one(store, "SELECT COUNT(*) FROM review")[0] == one(store, "SELECT COUNT(*) FROM flag_action")[0] == 0
    assert candidate_note.asked == []                    # nothing reached the interpreter


def test_a_signed_out_page_cannot_change_anything(store):
    with pytest.raises(AccessDenied):
        review_flag(store, ACCESS, None, current_flag_id(store), "reviewed")


# ------------------------------------------------------------------ notes (FR-3, K2)
def test_a_note_is_stored_dated_by_the_data_and_interpreted(store, manager):
    result = submit_note(store, ACCESS, manager, "  Home game Friday.  ", MockInterpreter(), CONFIG)
    assert (result.note_id, result.status) == ("UI-1", "interpreted") and result.candidate_id
    assert one(store, "SELECT note_date, note_text, status, interpreter_version FROM note") == (
        str(DATA_DAY), "Home game Friday.", "interpreted", "mock-rules-1")
    assert one(store, "SELECT path, rows_loaded FROM source_file WHERE path LIKE 'dashboard:%'") == (
        "dashboard:UI-1", 1)
    assert one(store, "SELECT status, decided_by FROM event_candidate") == ("proposed", None)
    assert one(store, "SELECT detail FROM audit_log WHERE action = 'submit_note'")[0] == "17 characters"


def test_only_the_note_text_and_the_datas_date_reach_the_interpreter(store, manager):
    interpreter = FakeInterpreter(answer=home_game(day(60)))
    submit_note(store, ACCESS, manager, "Home game Friday.", interpreter, CONFIG)
    assert interpreter.asked == [("Home game Friday.", DATA_DAY)]


def test_a_day_picked_on_the_calendar_is_written_into_the_note_and_becomes_the_events_date(store, manager):
    result = submit_note(store, ACCESS, manager, "Home game.", MockInterpreter(), CONFIG,
                         event_start=day(60))
    assert result.status == "interpreted"
    assert one(store, "SELECT note_text FROM note") == (f"Home game. (event date: {day(60)})",)
    assert one(store, "SELECT start_date, end_date FROM event_candidate") == (str(day(60)), str(day(60)))
    assert one(store, "SELECT detail FROM audit_log WHERE action = 'submit_note'")[0] == (
        f"{len(f'Home game. (event date: {day(60)})')} characters, for {day(60)}")


def test_a_range_picked_on_the_calendar_gives_the_event_both_dates(store, manager):
    submit_note(store, ACCESS, manager, "Town festival.", MockInterpreter(), CONFIG,
                event_start=day(61), event_end=day(63))
    assert one(store, "SELECT note_text FROM note") == (f"Town festival. (event dates: {day(61)} to {day(63)})",)
    assert one(store, "SELECT start_date, end_date FROM event_candidate") == (str(day(61)), str(day(63)))
    assert one(store, "SELECT detail FROM audit_log WHERE action = 'submit_note'")[0].endswith(
        f", for {day(61)} to {day(63)}")


def test_a_one_day_range_reads_as_a_single_date(store, manager):
    submit_note(store, ACCESS, manager, "Home game.", MockInterpreter(), CONFIG,
                event_start=day(60), event_end=day(60))
    assert one(store, "SELECT note_text FROM note")[0].endswith("(event date: " + str(day(60)) + ")")


def test_the_interpreter_is_sent_only_the_composed_text_and_the_datas_date(store, manager):
    interpreter = FakeInterpreter(answer=home_game(day(60)))
    submit_note(store, ACCESS, manager, "Home game.", interpreter, CONFIG, event_start=day(60))
    assert interpreter.asked == [(f"Home game. (event date: {day(60)})", DATA_DAY)]


def test_the_picked_day_beats_a_weekday_typed_in_the_note(store, manager):
    # day(56) is a Monday, so "Friday" alone would mean day(60); the manager picked day(62).
    submit_note(store, ACCESS, manager, "Home game Friday.", MockInterpreter(), CONFIG, event_start=day(62))
    assert one(store, "SELECT start_date FROM event_candidate")[0] == str(day(62))


@pytest.mark.parametrize("start, end, message", [
    (day(54), None, "can be entered from"),                  # before the window (yesterday is day 55)
    (day(71), None, "can be entered from"),                  # after it (14 days ahead is day 70)
    (day(60), day(71), "can be entered from"),               # a range that runs past it
    (day(62), day(60), "cannot end before it starts"),
    (None, day(60), "first day of the event"),
])
def test_a_day_outside_the_window_or_a_backwards_range_is_refused_before_anything_is_saved(
        store, manager, start, end, message):
    before = audit_count(store)
    with pytest.raises(ReviewError, match=message):
        submit_note(store, ACCESS, manager, "Home game.", MockInterpreter(), CONFIG,
                    event_start=start, event_end=end)
    assert one(store, "SELECT COUNT(*) FROM note")[0] == 0 and audit_count(store) == before


def test_the_edges_of_the_window_are_allowed(store, manager):
    submit_note(store, ACCESS, manager, "Home game.", MockInterpreter(), CONFIG, event_start=day(55))
    submit_note(store, ACCESS, manager, "Festival.", MockInterpreter(), CONFIG, event_start=day(70))
    assert one(store, "SELECT COUNT(*) FROM note")[0] == 2


def test_a_picked_day_still_needs_some_text_and_a_staff_user_still_cannot_submit(store, manager, staff):
    with pytest.raises(ReviewError, match="note is required"):
        submit_note(store, ACCESS, manager, "  ", MockInterpreter(), CONFIG, event_start=day(60))
    with pytest.raises(AccessDenied):
        submit_note(store, ACCESS, staff, "Home game.", MockInterpreter(), CONFIG, event_start=day(60))
    assert one(store, "SELECT COUNT(*) FROM note")[0] == 0


def test_the_composed_note_may_not_pass_the_length_limit(store, manager):
    with pytest.raises(ReviewError, match="longer than"):
        submit_note(store, ACCESS, manager, "x" * 990, MockInterpreter(), CONFIG, event_start=day(60))


def test_event_window_is_the_interpreters_window_around_the_datas_today(store):
    assert review.event_window(store, CONFIG) == (day(55), day(70))
    assert review.compose_note("  Home game.  ") == "Home game."


def test_note_ids_count_up_and_a_blank_or_long_note_is_refused(store, manager):
    submit_note(store, ACCESS, manager, "Home game Friday.", MockInterpreter(), CONFIG)
    assert submit_note(store, ACCESS, manager, "Back door sticky.", MockInterpreter(), CONFIG).note_id == "UI-2"
    for bad in ("", "   ", None, "x" * 1001):
        with pytest.raises(ReviewError):
            submit_note(store, ACCESS, manager, bad, MockInterpreter(), CONFIG)
    assert one(store, "SELECT COUNT(*) FROM note")[0] == 2


def test_a_note_that_is_not_an_event_makes_no_candidate(store, manager):
    result = submit_note(store, ACCESS, manager, "Back door sticky, maintenance called.",
                         MockInterpreter(), CONFIG)
    assert (result.status, result.candidate_id) == ("no_event", None)
    assert result.message.startswith("Not an event:")
    assert one(store, "SELECT COUNT(*) FROM event_candidate")[0] == 0


def test_an_invalid_answer_asks_for_a_rewrite(store, manager):
    result = submit_note(store, ACCESS, manager, "Home game Friday.",
                         FakeInterpreter(answer={"event_type": "parade"}), CONFIG)
    assert (result.status, result.candidate_id) == ("needs_rewrite", None)
    assert "rewrite" in result.message


def test_an_unavailable_interpreter_keeps_the_note_pending_and_a_retry_reads_it(store, manager):
    down = FakeInterpreter(error=ServiceUnavailable("timeout"))
    result = submit_note(store, ACCESS, manager, "Home game Friday.", down, CONFIG)
    assert (result.status, result.candidate_id) == ("pending", None)
    assert "unavailable" in result.message
    counts = retry_pending_notes(store, ACCESS, manager, MockInterpreter(), CONFIG)
    assert counts["interpreted"] == 1
    assert one(store, "SELECT status FROM note")[0] == "interpreted"
    assert audit_count(store, "retry_notes") == 1


# ------------------------------------------------------------------ events (K2)
def proposed_candidate(store, manager, text="Home game Friday."):
    return submit_note(store, ACCESS, manager, text, MockInterpreter(), CONFIG).candidate_id


def test_confirming_records_the_signed_in_user_and_the_datas_date(store, manager):
    candidate_id = proposed_candidate(store, manager)
    assert confirmed_events(store, DATA_DAY) == []              # not used until confirmed
    decide_event(store, ACCESS, manager, candidate_id, "confirm")
    status, who, when = one(store, "SELECT status, decided_by, decided_at FROM event_candidate")
    assert (status, who) == ("confirmed", "maria") and when.startswith(str(DATA_DAY))
    assert [event.candidate_id for event in confirmed_events(store, DATA_DAY)] == [candidate_id]
    assert one(store, "SELECT username, target FROM audit_log WHERE action = 'event_confirm'") == (
        "maria", f"candidate {candidate_id}")


def test_rejecting_keeps_the_event_out_of_the_forecast(store, manager):
    candidate_id = proposed_candidate(store, manager)
    decide_event(store, ACCESS, manager, candidate_id, "reject")
    assert one(store, "SELECT status, decided_by FROM event_candidate") == ("rejected", "maria")
    assert confirmed_events(store, DATA_DAY) == []


def test_editing_uses_the_new_values_and_keeps_the_original_proposal(store, manager):
    candidate_id = proposed_candidate(store, manager)
    proposed_json = one(store, "SELECT proposed_json FROM event_candidate")[0]
    decide_event(store, ACCESS, manager, candidate_id, "edit", CONFIG,
                 changes={"magnitude": "large", "direction": "lower"})
    assert one(store, "SELECT status, magnitude, direction, decided_by FROM event_candidate") == (
        "edited", "large", "lower", "maria")
    assert one(store, "SELECT proposed_json FROM event_candidate")[0] == proposed_json
    assert '"magnitude": "large"' not in proposed_json
    assert [event.edited for event in confirmed_events(store, DATA_DAY)] == [True]


def test_an_invalid_edit_or_a_second_decision_is_refused_and_leaves_no_audit_row(store, manager):
    candidate_id = proposed_candidate(store, manager)
    before = audit_count(store)
    with pytest.raises(ReviewError):
        decide_event(store, ACCESS, manager, candidate_id, "edit", CONFIG,
                     changes={"start_date": day(70).isoformat(), "end_date": day(60).isoformat()})
    assert one(store, "SELECT status FROM event_candidate")[0] == "proposed"
    assert audit_count(store) == before
    decide_event(store, ACCESS, manager, candidate_id, "confirm")
    before = audit_count(store)
    with pytest.raises(ReviewError, match="already confirmed"):
        decide_event(store, ACCESS, manager, candidate_id, "reject")
    with pytest.raises(ReviewError, match="decision is"):
        decide_event(store, ACCESS, manager, candidate_id, "approve")
    assert audit_count(store) == before
    assert one(store, "SELECT status FROM event_candidate")[0] == "confirmed"


def test_an_unknown_candidate_is_refused(store, manager):
    with pytest.raises(ReviewError, match="no such candidate"):
        decide_event(store, ACCESS, manager, 999, "confirm")


# ------------------------------------------------------------------ exceptions
def test_resolving_an_exception_needs_a_note_and_changes_no_data(store, manager):
    store.execute("INSERT INTO exception (type, record_ref, reason, created_at) "
                  "VALUES ('missing_expiration', 'L9', 'no date', 'now')")
    exception_id = one(store, "SELECT id FROM exception WHERE record_ref = 'L9'")[0]
    before = snapshot(store)
    for blank in ("", "  ", None):
        with pytest.raises(ReviewError, match="note is required"):
            resolve_exception(store, ACCESS, manager, exception_id, blank)
    resolve_exception(store, ACCESS, manager, exception_id, "Supplier confirmed the date by phone.")
    assert one(store, "SELECT status, resolved_by, resolution_note FROM exception WHERE id = ?",
               (exception_id,)) == ("resolved", "maria", "Supplier confirmed the date by phone.")
    assert snapshot(store) == before
    with pytest.raises(ReviewError, match="already resolved"):
        resolve_exception(store, ACCESS, manager, exception_id, "again")
    with pytest.raises(ReviewError, match="No such exception"):
        resolve_exception(store, ACCESS, manager, 9999, "x")


# ------------------------------------------------------------------ refresh (D5)
def test_a_refresh_runs_the_engine_and_logs_it(store, manager):
    runs_before = one(store, "SELECT COUNT(*) FROM run")[0]
    result = refresh(store, ACCESS, manager, CONFIG)
    assert one(store, "SELECT COUNT(*) FROM run")[0] == runs_before + 1 and result.flags
    assert one(store, "SELECT COUNT(*) FROM refresh_lock")[0] == 0           # released
    details = [row[0] for row in store.execute(
        "SELECT detail FROM audit_log WHERE action = 'refresh' ORDER BY id")]
    assert details[0] == "started" and details[1].startswith("as of 2026-07-27, 1 flags")


def test_a_second_refresh_while_one_runs_is_refused_and_logged(store, manager):
    store.execute("INSERT INTO refresh_lock VALUES (1, ?, 'maria')",
                  (dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),))
    store.commit()
    runs_before = one(store, "SELECT COUNT(*) FROM run")[0]
    with pytest.raises(RefreshBusy, match="already running"):
        refresh(store, ACCESS, manager, CONFIG)
    assert one(store, "SELECT COUNT(*) FROM run")[0] == runs_before
    assert one(store, "SELECT COUNT(*) FROM refresh_lock")[0] == 1            # not stolen
    assert one(store, "SELECT outcome FROM audit_log WHERE action = 'refresh' "
                      "ORDER BY id DESC LIMIT 1")[0] == "denied"


def test_a_crashed_refreshs_old_lock_does_not_block_for_ever(store, manager):
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=review.REFRESH_LOCK_MINUTES + 1))
    store.execute("INSERT INTO refresh_lock VALUES (1, ?, 'maria')", (old.isoformat(timespec="seconds"),))
    store.commit()
    assert refresh(store, ACCESS, manager, CONFIG).flags


def test_a_failed_refresh_keeps_the_last_good_results_and_releases_the_lock(store, manager, monkeypatch):
    def broken(connection, config, as_of=None):
        raise RuntimeError("model blew up")
    monkeypatch.setattr(review.pipeline, "run_risk", broken)
    runs_before = one(store, "SELECT COUNT(*) FROM run")[0]
    with pytest.raises(ReviewError, match="last good results"):
        refresh(store, ACCESS, manager, CONFIG)
    assert one(store, "SELECT COUNT(*) FROM run")[0] == runs_before
    assert one(store, "SELECT COUNT(*) FROM refresh_lock")[0] == 0
    assert "failed at forecast_risk: RuntimeError: model blew up" in [row[0] for row in store.execute(
        "SELECT detail FROM audit_log WHERE action = 'refresh'")]
    assert one(store, "SELECT origin, status, failed_stage FROM pipeline_run ORDER BY id DESC LIMIT 1") == (
        "refresh", "failed", "forecast_risk")


# ------------------------------------------------------------------ no connection to anything (E7)
ALLOWED_IMPORTS = {"__future__", "argparse", "ast", "datetime", "dataclasses", "getpass", "hashlib",
                   "hmac", "json", "os", "pathlib", "re", "sqlite3", "typing", "yaml", "src",
                   "streamlit", "dotenv", "collections", "itertools", "html", "textwrap", "calendar"}


def imported_modules(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize("path", ["src/review.py", "src/access.py", "src/views.py"])
def test_the_layer_imports_nothing_that_could_reach_ordering_pricing_or_a_register(path):
    root = Path(__file__).resolve().parent.parent
    assert imported_modules(root / path) <= ALLOWED_IMPORTS
