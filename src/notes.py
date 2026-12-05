"""Event notes and the confirmation gate (C3, first part).

A manager's note is interpreted (src/interpreter.py) into at most one event candidate. A
candidate starts as 'proposed' and has no effect on anything. Only a manager's decision moves
it on: 'confirmed', 'edited' (confirmed with changes) or 'rejected'. The forecast reads events
only through confirmed_events(), so an unconfirmed or rejected event can never reach it (K2).
What the interpreter proposed is kept as written, whatever the manager later edits.

The interpretation contract (report I2) is checked here, whoever produced the answer: an event
type from a fixed list (or no_event), start and end dates inside a window around today,
a direction, a magnitude, and a short rationale.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass

from src.db import now_text

EVENT_TYPES = ("home_game", "festival", "severe_weather", "promotion")
NO_EVENT = "no_event"
DIRECTIONS = ("higher", "lower")
MAGNITUDES = ("small", "moderate", "large")
EDITABLE_FIELDS = ("event_type", "start_date", "end_date", "direction", "magnitude", "rationale")


class InvalidInterpretation(Exception):
    """The interpreter's answer does not meet the contract. The message says which rule."""


class GateError(Exception):
    """A decision the gate does not allow (unknown candidate, or one already decided)."""


@dataclass(frozen=True)
class Interpretation:
    event_type: str
    start_date: dt.date | None
    end_date: dt.date | None
    direction: str | None
    magnitude: str | None
    rationale: str

    @property
    def is_event(self):
        return self.event_type != NO_EVENT

    def to_json(self):
        return dict(event_type=self.event_type,
                    start_date=self.start_date.isoformat() if self.start_date else None,
                    end_date=self.end_date.isoformat() if self.end_date else None,
                    direction=self.direction, magnitude=self.magnitude,
                    rationale=self.rationale)


@dataclass(frozen=True)
class ConfirmedEvent:
    candidate_id: int
    note_id: str
    event_type: str
    start_date: dt.date
    end_date: dt.date
    direction: str
    magnitude: str
    decided_on: dt.date
    edited: bool


@dataclass(frozen=True)
class Note:
    note_id: str
    note_date: dt.date
    note_text: str


# ------------------------------------------------------------------ the contract
def parse_iso_date(value, field):
    if not isinstance(value, str):
        raise InvalidInterpretation(f"{field} must be a YYYY-MM-DD text, got {value!r}")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise InvalidInterpretation(f"{field} is not a valid YYYY-MM-DD date: {value!r}") from None


def validate_interpretation(raw, today, config):
    """Check an interpreter's answer (a dict) against the contract and return an
    Interpretation. Raises InvalidInterpretation with the reason otherwise."""
    if not isinstance(raw, dict):
        raise InvalidInterpretation("the answer is not a JSON object")
    event_type = raw.get("event_type")
    if event_type not in EVENT_TYPES + (NO_EVENT,):
        raise InvalidInterpretation(f"event_type {event_type!r} is not one of "
                                    + ", ".join(EVENT_TYPES + (NO_EVENT,)))
    rationale = raw.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        raise InvalidInterpretation("rationale is missing")
    if len(rationale) > config.rationale_max_chars:
        raise InvalidInterpretation(
            f"rationale is {len(rationale)} characters, at most {config.rationale_max_chars}")
    if event_type == NO_EVENT:
        return Interpretation(NO_EVENT, None, None, None, None, rationale.strip())

    start = parse_iso_date(raw.get("start_date"), "start_date")
    end = parse_iso_date(raw.get("end_date"), "end_date")
    if start > end:
        raise InvalidInterpretation(f"start_date {start} is after end_date {end}")
    earliest = today - dt.timedelta(days=config.event_window_back_days)
    latest = today + dt.timedelta(days=config.event_window_ahead_days)
    if start < earliest or end > latest:
        raise InvalidInterpretation(f"dates {start} to {end} are outside {earliest} to {latest}")
    if raw.get("direction") not in DIRECTIONS:
        raise InvalidInterpretation(f"direction {raw.get('direction')!r} is not higher or lower")
    if raw.get("magnitude") not in MAGNITUDES:
        raise InvalidInterpretation(
            f"magnitude {raw.get('magnitude')!r} is not one of " + ", ".join(MAGNITUDES))
    return Interpretation(event_type, start, end, raw["direction"], raw["magnitude"],
                          rationale.strip())


# ------------------------------------------------------------ notes and proposals
def pending_notes(connection):
    return [Note(note_id, dt.date.fromisoformat(note_date), text) for note_id, note_date, text in
            connection.execute("SELECT note_id, note_date, note_text FROM note "
                               "WHERE status = 'pending' ORDER BY note_date, note_id")]


def _pending_note(connection, note_id):
    row = connection.execute("SELECT status FROM note WHERE note_id = ?", (note_id,)).fetchone()
    if row is None:
        raise ValueError(f"no such note: {note_id}")
    if row[0] != "pending":
        raise ValueError(f"note {note_id} is {row[0]}, not pending")


def propose(connection, note_id, interpretation, interpreter_version):
    """Record the interpreter's answer for a pending note. An event becomes a 'proposed'
    candidate (its id is returned); no_event only marks the note, with the rationale."""
    with connection:
        _pending_note(connection, note_id)
        if not interpretation.is_event:
            connection.execute(
                "UPDATE note SET status = 'no_event', rationale = ?, interpreter_version = ? "
                "WHERE note_id = ?", (interpretation.rationale, interpreter_version, note_id))
            return None
        proposal = interpretation.to_json()
        candidate_id = connection.execute(
            "INSERT INTO event_candidate (note_id, event_type, start_date, end_date, direction, "
            "magnitude, rationale, interpreter_version, proposed_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (note_id, proposal["event_type"], proposal["start_date"], proposal["end_date"],
             proposal["direction"], proposal["magnitude"], proposal["rationale"],
             interpreter_version, json.dumps(proposal, sort_keys=True))).lastrowid
        connection.execute("UPDATE note SET status = 'interpreted', interpreter_version = ? "
                           "WHERE note_id = ?", (interpreter_version, note_id))
        return candidate_id


def mark_needs_rewrite(connection, note_id, reason, interpreter_version):
    """The interpreter gave no valid answer: the manager is asked to rewrite the note."""
    with connection:
        _pending_note(connection, note_id)
        connection.execute(
            "UPDATE note SET status = 'needs_rewrite', rationale = ?, interpreter_version = ? "
            "WHERE note_id = ?", (reason, interpreter_version, note_id))


# ------------------------------------------------------------------- the gate
def _decide(connection, candidate_id, status, decided_by, decided_at, changes=None):
    if not isinstance(decided_by, str) or not decided_by.strip():
        raise GateError("a decision needs the name of who made it")
    values = {"status": status, "decided_by": decided_by.strip(),
              "decided_at": decided_at or now_text(), **(changes or {})}
    with connection:
        row = connection.execute("SELECT status FROM event_candidate WHERE id = ?",
                                 (candidate_id,)).fetchone()
        if row is None:
            raise GateError(f"no such candidate: {candidate_id}")
        if row[0] != "proposed":
            raise GateError(f"candidate {candidate_id} is already {row[0]}")
        assignments = ", ".join(f"{column} = ?" for column in values)
        connection.execute(f"UPDATE event_candidate SET {assignments} WHERE id = ?",
                           [*values.values(), candidate_id])


def confirm(connection, candidate_id, decided_by, decided_at=None):
    _decide(connection, candidate_id, "confirmed", decided_by, decided_at)


def reject(connection, candidate_id, decided_by, decided_at=None):
    _decide(connection, candidate_id, "rejected", decided_by, decided_at)


def edit(connection, candidate_id, decided_by, changes, today, config, decided_at=None):
    """Confirm a candidate with changes. The edited event must meet the same contract as an
    interpreter's answer, as of `today`; the original proposal stays in proposed_json."""
    unknown = sorted(set(changes) - set(EDITABLE_FIELDS))
    if unknown:
        raise ValueError(f"cannot edit: {', '.join(unknown)}")
    row = connection.execute(
        "SELECT event_type, start_date, end_date, direction, magnitude, rationale "
        "FROM event_candidate WHERE id = ?", (candidate_id,)).fetchone()
    if row is None:
        raise GateError(f"no such candidate: {candidate_id}")
    merged = dict(zip(EDITABLE_FIELDS, row))
    merged.update({key: value.isoformat() if isinstance(value, dt.date) else value
                   for key, value in changes.items()})
    if merged["event_type"] == NO_EVENT:
        raise InvalidInterpretation("an event cannot be edited into no_event; reject it instead")
    edited = validate_interpretation(merged, today, config).to_json()
    _decide(connection, candidate_id, "edited", decided_by, decided_at,
            {field: edited[field] for field in EDITABLE_FIELDS})


SYNTHETIC_DECIDER = "synthetic backfill"


def confirm_all_synthetic(connection):
    """Confirm every still-proposed candidate, as 'synthetic backfill', stamped on its note's own
    date. Only for generated history, so the model has past events to learn from; live notes
    always go through a manager's decision. Returns how many were confirmed."""
    proposed = connection.execute(
        "SELECT event_candidate.id, note.note_date FROM event_candidate "
        "JOIN note ON note.note_id = event_candidate.note_id "
        "WHERE event_candidate.status = 'proposed' ORDER BY event_candidate.id").fetchall()
    for candidate_id, note_date in proposed:
        confirm(connection, candidate_id, SYNTHETIC_DECIDER, f"{note_date}T09:00:00+00:00")
    return len(proposed)


def confirmed_events(connection, known_through):
    """The events the forecast may use: confirmed or edited, and decided on or before
    known_through (a date), so a decision that did not yet exist is never used."""
    return [ConfirmedEvent(row[0], row[1], row[2], dt.date.fromisoformat(row[3]),
                           dt.date.fromisoformat(row[4]), row[5], row[6],
                           dt.date.fromisoformat(row[7][:10]), row[8] == "edited")
            for row in connection.execute(
                "SELECT id, note_id, event_type, start_date, end_date, direction, magnitude, "
                "decided_at, status FROM event_candidate "
                "WHERE status IN ('confirmed', 'edited') AND substr(decided_at, 1, 10) <= ? "
                "ORDER BY start_date, id", (known_through.isoformat(),))]
