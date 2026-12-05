"""Review service (C7, write side): everything the dashboard can change.

The page calls these functions and nothing else. Each one asks `authorize` first, writes in one
transaction together with its audit row (so a change and its record are kept or lost together),
and refuses anything the rules do not allow. Nothing here orders, rotates, discards or marks
anything down: an action is only written down after the manager has taken it elsewhere
(report FR-9, NFR-5).

Dates. The page's "today" is the data's date, the as-of date of the latest run (design draft D6),
so an event confirmed here is stamped with that date and reaches the forecast at the next refresh.
The audit log and the review and action rows keep the real time.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from src import notes
from src.access import audit, authorize
from src.db import now_text
from src.ingest import NOTE_MAX_CHARS, register_source_file
from src.interpreter import interpret_pending
import src.pipeline as pipeline
from src.stock import as_of_date

DECISIONS = ("reviewed", "dismissed", "reopened")
# What a manager can record as taken. Markdown is not offered and never suggested (NFR-5).
ACTION_KINDS = ("order_reduced", "rotation_tightened", "stock_moved", "other")
ACTION_DETAIL_MAX = 500
REASON_MAX = 500
REFRESH_LOCK_MINUTES = 10


class ReviewError(Exception):
    """A request the rules do not allow. The message is safe to show to the user."""


class RefreshBusy(ReviewError):
    """Another refresh is running."""


def _stamp():
    """The real time, to the microsecond, so two decisions in one second keep their order."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


# ------------------------------------------------------------------ the data's date
def latest_run(connection):
    """(run id, as-of date) of the newest run, or None."""
    row = connection.execute("SELECT id, as_of FROM run ORDER BY id DESC LIMIT 1").fetchone()
    return (row[0], dt.date.fromisoformat(row[1])) if row else None


def data_today(connection):
    """The page's 'today': the latest run's as-of date, else the day after the last sales."""
    run = latest_run(connection)
    today = run[1] if run else as_of_date(connection)
    if today is None:
        raise ReviewError("No data is loaded yet.")
    return today


def _text(value, name, maximum, required=True):
    value = (value or "").strip()
    if required and not value:
        raise ReviewError(f"{name} is required.")
    if len(value) > maximum:
        raise ReviewError(f"{name} is longer than {maximum} characters.")
    return value


# ------------------------------------------------------------ flags: review and action
def _current_flag(connection, flag_id):
    """(line_id, projected_unsold, status) of a flag in the latest run. A flag of an older run
    cannot be changed: the manager works on the current list."""
    row = connection.execute(
        "SELECT flag.run_id, flag.line_id, flag.projected_unsold, flag.status "
        "FROM flag WHERE flag.id = ?", (flag_id,)).fetchone()
    if row is None:
        raise ReviewError("No such flag.")
    run = latest_run(connection)
    if run is None or row[0] != run[0]:
        raise ReviewError("That flag is from an older run. Reload the list.")
    return row[1], row[2], row[3]


def review_flag(connection, config, user, flag_id, decision, reason=""):
    """Mark a flag reviewed, dismissed (a reason is required) or reopened. The decision applies
    to the lot, so it carries over to later runs. Returns the lot's new status."""
    user = authorize(connection, config, user, "review")
    if decision not in DECISIONS:
        raise ReviewError(f"A decision is one of {', '.join(DECISIONS)}.")
    reason = _text(reason, "A reason", REASON_MAX, required=decision == "dismissed")
    line_id, projected, status = _current_flag(connection, flag_id)
    new_status = "open" if decision == "reopened" else decision
    if new_status == status:
        raise ReviewError(f"This flag is already {status}.")
    with connection:
        audit(connection, user.username, f"flag_{decision}", f"flag {flag_id}, lot {line_id}",
              reason, commit=False)
        connection.execute(
            "INSERT INTO review (line_id, flag_id, reviewer, decision, reason, projected_unsold, "
            "decided_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (line_id, flag_id, user.username, decision, reason, projected, _stamp()))
        connection.execute("UPDATE flag SET status = ? WHERE line_id = ?", (new_status, line_id))
    return new_status


def record_action(connection, config, user, flag_id, kind, detail=""):
    """Write down an action the manager took outside the system. Only a record is made."""
    user = authorize(connection, config, user, "review")
    if kind not in ACTION_KINDS:
        raise ReviewError(f"An action is one of {', '.join(ACTION_KINDS)}.")
    detail = _text(detail, "A description", ACTION_DETAIL_MAX, required=kind == "other")
    line_id, _, _ = _current_flag(connection, flag_id)
    with connection:
        audit(connection, user.username, "flag_action", f"flag {flag_id}, lot {line_id}",
              f"{kind}: {detail}", commit=False)
        connection.execute(
            "INSERT INTO flag_action (line_id, flag_id, kind, detail, recorded_by, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (line_id, flag_id, kind, detail, user.username, _stamp()))


# ------------------------------------------------------------------ notes and events
@dataclass(frozen=True)
class NoteResult:
    note_id: str
    status: str                  # pending, interpreted, no_event, needs_rewrite
    candidate_id: int | None
    message: str


def _next_note_id(connection):
    highest = connection.execute(
        "SELECT MAX(CAST(substr(note_id, 4) AS INTEGER)) FROM note WHERE note_id LIKE 'UI-%'"
    ).fetchone()[0]
    return f"UI-{(highest or 0) + 1}"


def _note_result(connection, note_id):
    status, rationale = connection.execute(
        "SELECT status, rationale FROM note WHERE note_id = ?", (note_id,)).fetchone()
    candidate = connection.execute("SELECT id FROM event_candidate WHERE note_id = ?",
                                   (note_id,)).fetchone()
    message = {
        "interpreted": "Review the proposed event below and confirm, edit or reject it.",
        "no_event": f"Not an event: {rationale}",
        "needs_rewrite": f"The note could not be read ({rationale}). Please rewrite it.",
        "pending": "The interpreter is unavailable. The note is saved and will be read when "
                   "you try again.",
    }[status]
    return NoteResult(note_id, status, candidate[0] if candidate else None, message)


def event_window(connection, pipeline_config):
    """(first, last) day an event may be entered for: the interpreter's date window around the
    data's today (report I2: yesterday to 14 days ahead)."""
    today = data_today(connection)
    return (today - dt.timedelta(days=pipeline_config.event_window_back_days),
            today + dt.timedelta(days=pipeline_config.event_window_ahead_days))


def compose_note(text, event_start=None, event_end=None):
    """The note as it is stored and sent: what the manager wrote, with the day or days they picked
    on the calendar written out in full, so the interpreter is sent only note text and today's
    date, as before."""
    text = text.strip()
    if event_start is None:
        return text
    if event_end is None or event_end == event_start:
        return f"{text} (event date: {event_start.isoformat()})"
    return f"{text} (event dates: {event_start.isoformat()} to {event_end.isoformat()})"


def submit_note(connection, config, user, text, interpreter, pipeline_config, event_start=None,
                event_end=None):
    """Store a manager's note and have the interpreter read it. Only the note text and the
    data's date are ever sent to the interpreter. A day (or first and last day) picked on the
    calendar is written into the note, so the manager need not type the date."""
    user = authorize(connection, config, user, "submit_note")
    text = _text(text, "The note", NOTE_MAX_CHARS)
    today = data_today(connection)
    if event_end is not None and event_start is None:
        raise ReviewError("Pick the first day of the event.")
    if event_start is not None:
        first, last = event_window(connection, pipeline_config)
        event_end = event_end or event_start
        if event_end < event_start:
            raise ReviewError("The event cannot end before it starts.")
        if event_start < first or event_end > last:
            raise ReviewError(f"An event can be entered from {first} to {last}.")
    text = _text(compose_note(text, event_start, event_end), "The note", NOTE_MAX_CHARS)
    detail = f"{len(text)} characters"
    if event_start is not None:
        detail += f", for {event_start}" + (f" to {event_end}" if event_end != event_start else "")
    with connection:
        note_id = _next_note_id(connection)
        file_id = register_source_file(connection, f"dashboard:{note_id}", None, "loaded")
        connection.execute("UPDATE source_file SET rows_read = 1, rows_loaded = 1 WHERE id = ?",
                           (file_id,))
        connection.execute(
            "INSERT INTO note (note_id, note_date, note_text, source_file_id) VALUES (?, ?, ?, ?)",
            (note_id, today.isoformat(), text, file_id))
        audit(connection, user.username, "submit_note", note_id, detail, commit=False)
    interpret_pending(connection, interpreter, pipeline_config)
    return _note_result(connection, note_id)


def retry_pending_notes(connection, config, user, interpreter, pipeline_config):
    """Ask the interpreter again for notes it could not reach. Returns the counts."""
    user = authorize(connection, config, user, "submit_note")
    counts = interpret_pending(connection, interpreter, pipeline_config)
    audit(connection, user.username, "retry_notes", "", ", ".join(f"{n} {k}" for k, n in
                                                                  counts.items()))
    return counts


def decide_event(connection, config, user, candidate_id, decision, pipeline_config=None,
                 changes=None):
    """Confirm, edit or reject a proposed event, as the signed-in user. A confirmed or edited
    event is stamped with the data's date and reaches the forecast at the next refresh."""
    user = authorize(connection, config, user, "decide_event")
    if decision not in ("confirm", "edit", "reject"):
        raise ReviewError("A decision is confirm, edit or reject.")
    today = data_today(connection)
    decided_at = f"{today.isoformat()}T{dt.datetime.now(dt.timezone.utc).strftime('%H:%M:%S')}+00:00"
    try:
        with connection:
            audit(connection, user.username, f"event_{decision}", f"candidate {candidate_id}",
                  "", commit=False)
            if decision == "confirm":
                notes.confirm(connection, candidate_id, user.username, decided_at)
            elif decision == "reject":
                notes.reject(connection, candidate_id, user.username, decided_at)
            else:
                notes.edit(connection, candidate_id, user.username, changes or {}, today,
                           pipeline_config, decided_at)
    except (notes.GateError, notes.InvalidInterpretation) as error:
        raise ReviewError(str(error)) from None


# ---------------------------------------------------------------------- exceptions
def resolve_exception(connection, config, user, exception_id, note):
    """Mark an exception resolved, with a note. The data itself is not changed."""
    user = authorize(connection, config, user, "resolve_exception")
    note = _text(note, "A note", REASON_MAX)
    with connection:
        row = connection.execute("SELECT status FROM exception WHERE id = ?",
                                 (exception_id,)).fetchone()
        if row is None:
            raise ReviewError("No such exception.")
        if row[0] != "open":
            raise ReviewError("This exception is already resolved.")
        audit(connection, user.username, "exception_resolved", f"exception {exception_id}", note,
              commit=False)
        connection.execute(
            "UPDATE exception SET status = 'resolved', resolved_by = ?, resolved_at = ?, "
            "resolution_note = ? WHERE id = ?", (user.username, now_text(), note, exception_id))


# ------------------------------------------------------------------------- refresh
def _acquire_refresh_lock(connection, username):
    now = dt.datetime.now(dt.timezone.utc)
    stale = (now - dt.timedelta(minutes=REFRESH_LOCK_MINUTES)).isoformat(timespec="seconds")
    connection.commit()
    connection.execute("BEGIN IMMEDIATE")          # takes the write lock, so two cannot both pass
    try:
        connection.execute("DELETE FROM refresh_lock WHERE started_at < ?", (stale,))
        row = connection.execute("SELECT started_at, started_by FROM refresh_lock").fetchone()
        if row:
            raise RefreshBusy(f"A refresh is already running (started {row[0][11:16]} UTC "
                              f"by {row[1]}).")
        connection.execute("INSERT INTO refresh_lock (id, started_at, started_by) VALUES (1, ?, ?)",
                           (now.isoformat(timespec="seconds"), username))
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def refresh(connection, config, user, pipeline_config):
    """Re-run the forecast and the risk engine now (the 'Refresh forecasts' button). One at a
    time; if it fails, nothing is written and the last good results stay. Returns the RunResult."""
    user = authorize(connection, config, user, "refresh")
    try:
        _acquire_refresh_lock(connection, user.username)
    except RefreshBusy as busy:
        audit(connection, user.username, "refresh", detail=str(busy), outcome="denied")
        raise
    audit(connection, user.username, "refresh", detail="started")
    try:
        outcome = pipeline.run_pipeline(connection, pipeline_config, origin="refresh")
    finally:
        with connection:
            connection.execute("DELETE FROM refresh_lock")
    if outcome.status != "ok":
        audit(connection, user.username, "refresh",
              detail=f"failed at {outcome.failed_stage}: {outcome.reason}"[:500])
        raise ReviewError("The refresh failed. The last good results are still shown.")
    result = outcome.run
    audit(connection, user.username, "refresh", f"run {result.run_id}",
          f"as of {result.as_of}, {len(result.flags)} flags, {result.forecast_source} forecast")
    return result
