"""Event interpreter (C3): turn a manager's free-text note into a structured answer.

An interpreter takes the note text and today's date and returns a dict that
src/notes.validate_interpretation checks against the contract (report I2). Nothing an
interpreter says has any effect until a manager confirms it (src/notes.py).

interpret_note() tries an answer, retries once if it is invalid, and reports what happened.
interpret_pending() does that for every pending note and records the outcome: a proposed
candidate, a no_event note, a note that needs a rewrite (two invalid answers, with an
exception), or a note left pending because the service was unavailable (with an exception).
Each note is interpreted as of its own date, so a note written on Wednesday that says
"Friday" means that week's Friday however late it is processed.

MockInterpreter is a deterministic rule-based stand-in used when no API key is set. Anything
that shows a candidate must show label() while the mock is in use. ClaudeInterpreter asks the
Anthropic API instead and is used when ANTHROPIC_API_KEY is set; the only things it ever sends
are a fixed instruction text, today's date and the note (NFR-6).

Usage:
    python -m src.interpreter --db data/deli.db [--confirm-synthetic]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from dataclasses import dataclass

import anthropic
from dotenv import load_dotenv

from src.db import (INTERPRETER_INVALID, INTERPRETER_UNAVAILABLE, connect, initialize,
                    record_exception_once)
from src.notes import (DIRECTIONS, EVENT_TYPES, MAGNITUDES, NO_EVENT, InvalidInterpretation,
                       Interpretation, confirm_all_synthetic, mark_needs_rewrite, pending_notes,
                       propose, validate_interpretation)
from src.pipeline_config import load_config

MOCK_VERSION = "mock-rules-1"
MOCK_LABEL = "Mock interpreter"


class ServiceUnavailable(Exception):
    """The interpreter's service could not be reached or failed; try again later."""


def label(version):
    """What to show next to a candidate: a visible warning for the mock, else the version."""
    return MOCK_LABEL if version.startswith("mock") else version


# ----------------------------------------------------------------------- the mock
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
UNCERTAIN = re.compile(r"\b(might|maybe|may|could|not sure|someone said|heard|sometime|no dates)\b")
PAST = re.compile(r"\blast\b")
# First match wins, so a note that mentions both a storm and a game is read as the storm.
EVENT_RULES = (
    ("severe_weather", "lower", "moderate",
     r"\b(storm|ice|snow|blizzard|hurricane|tornado|flood|heavy rain|advisory)\b"),
    ("promotion", "higher", "small",
     r"\b(promo|promotion|sale|coupon|discount|flyer|buy one get one)\b"),
    ("festival", "higher", "large", r"\b(festival|fair|parade|carnival|farmers market)\b"),
    ("home_game", "higher", "moderate",
     r"\b(game|playoff|homecoming|regional|tournament)\b"),
)


def mock_keywords():
    """{event type: the words the mock looks for}, read from EVENT_RULES so the dashboard's
    examples can never drift from what the mock actually matches."""
    return {kind: pattern[pattern.index("(") + 1:pattern.rindex(")")].split("|")
            for kind, _, _, pattern in EVENT_RULES}


def _no_event(reason):
    return dict(event_type=NO_EVENT, start_date=None, end_date=None, direction=None,
                magnitude=None, rationale=reason)


def _dates_in(text, today):
    """The dates a note refers to, as (first, last), or None if it names no day. A date written
    YYYY-MM-DD is used exactly as written (the dashboard puts the day a manager picked on its
    calendar into the note this way) and beats any weekday name; otherwise a weekday name means
    its next occurrence, today included."""
    explicit = _explicit_dates(text)
    if explicit:
        return min(explicit), max(explicit)
    found = []
    if re.search(r"\b(today|tonight)\b", text):
        found.append(today)
    if re.search(r"\btomorrow\b", text):
        found.append(today + dt.timedelta(days=1))
    for number, name in enumerate(WEEKDAYS):
        if re.search(rf"\b{name}\b", text):
            found.append(today + dt.timedelta(days=(number - today.weekday()) % 7))
    if re.search(r"\bthis weekend\b", text):
        if today.weekday() == 6:                    # on Sunday, the weekend is today
            found.append(today)
        else:
            saturday = today + dt.timedelta(days=5 - today.weekday())
            found += [saturday, saturday + dt.timedelta(days=1)]
    return (min(found), max(found)) if found else None


ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def _explicit_dates(text):
    found = []
    for year, month, day in ISO_DATE.findall(text):
        try:
            found.append(dt.date(int(year), int(month), int(day)))
        except ValueError:
            pass                                    # 2026-02-31 is not a day
    return found


class MockInterpreter:
    version = MOCK_VERSION

    def label(self):
        return MOCK_LABEL

    def interpret(self, note_text, today):
        text = note_text.lower()
        if UNCERTAIN.search(text):
            return _no_event("The note is uncertain, so nothing should change the forecast.")
        if PAST.search(text):
            return _no_event("The note is about something that already happened.")
        rule = next(((kind, direction, magnitude) for kind, direction, magnitude, pattern
                     in EVENT_RULES if re.search(pattern, text)), None)
        if rule is None:
            return _no_event("The note does not describe an event that affects sales.")
        window = _dates_in(text, today)
        if window is None:
            return _no_event("The note names no day, so the event cannot be placed.")
        kind, direction, magnitude = rule
        return dict(event_type=kind, start_date=window[0].isoformat(),
                    end_date=window[1].isoformat(), direction=direction, magnitude=magnitude,
                    rationale=f"Mentions a {kind.replace('_', ' ')} on "
                              f"{WEEKDAYS[window[0].weekday()].title()}.")


# ------------------------------------------------------------------ one note, many
@dataclass
class Outcome:
    interpretation: Interpretation | None
    attempts: int
    reason: str | None = None          # why the last answer was invalid
    unavailable: str | None = None     # the service error, if it could not be reached


def interpret_note(interpreter, note_text, today, config):
    """Ask for an answer and check it; one retry if it is invalid (report I2)."""
    reason = None
    for attempt in (1, 2):
        try:
            raw = interpreter.interpret(note_text, today)
            return Outcome(validate_interpretation(raw, today, config), attempt)
        except InvalidInterpretation as error:
            reason = str(error)
        except ServiceUnavailable as error:
            return Outcome(None, attempt, unavailable=str(error))
    return Outcome(None, 2, reason=reason)


def interpret_pending(connection, interpreter, config):
    """Interpret every pending note and record the outcome. Returns counts by outcome.
    If the service is unavailable the remaining notes are left pending for the next run."""
    counts = dict(interpreted=0, no_event=0, needs_rewrite=0, unavailable=0)
    for note in pending_notes(connection):
        outcome = interpret_note(interpreter, note.note_text, note.note_date, config)
        if outcome.unavailable:
            with connection:
                record_exception_once(
                    connection, INTERPRETER_UNAVAILABLE, note.note_id,
                    f"interpreter unavailable ({outcome.unavailable}); the note stays pending")
            counts["unavailable"] += 1
            break
        if outcome.interpretation is None:
            reason = f"no valid answer after one retry: {outcome.reason}"
            mark_needs_rewrite(connection, note.note_id, reason, interpreter.version)
            with connection:
                record_exception_once(connection, INTERPRETER_INVALID, note.note_id,
                                      f"{reason}; please rewrite the note")
            counts["needs_rewrite"] += 1
            continue
        propose(connection, note.note_id, outcome.interpretation, interpreter.version)
        counts["interpreted" if outcome.interpretation.is_event else "no_event"] += 1
    return counts


# ------------------------------------------------------------ the Claude interpreter
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "event_type": {"type": "string", "enum": [*EVENT_TYPES, NO_EVENT]},
        "start_date": {"type": "string"},
        "end_date": {"type": "string"},
        "direction": {"type": "string", "enum": [*DIRECTIONS, "none"]},
        "magnitude": {"type": "string", "enum": [*MAGNITUDES, "none"]},
        "rationale": {"type": "string"},
    },
    "required": ["event_type", "start_date", "end_date", "direction", "magnitude", "rationale"],
    "additionalProperties": False,
}


def build_system_prompt(config):
    """The fixed instruction text. It holds no store data, only the task and the contract."""
    return f"""You read short free-text notes written by the manager of a grocery store deli and decide whether each note describes an event that will change how much the deli sells.

Answer with one JSON object that follows the schema you are given.

event_type is one of:
- home_game: a local sports game, including school and amateur games, that brings crowds to town
- festival: a festival, fair, parade or similar community gathering
- severe_weather: a storm, ice, heavy rain or wind, or other weather bad enough to keep people home
- promotion: a sale or advertised promotion run by the store
- no_event: anything else

Use no_event when the note is not about an event that affects sales (maintenance, staffing, deliveries, reminders), when it is about something that already happened, when it is uncertain or only a rumor ("might", "not sure", "someone said", "maybe"), or when it gives no day you can place. When in doubt, use no_event: nothing enters the forecast on a guess.

If the note gives a date written YYYY-MM-DD, use exactly that date (or that range of dates): it is the day the manager chose. Otherwise you are given today's date; resolve relative days from it: a weekday name means the next time that day comes, today included; "tomorrow" is the day after today; "this weekend" is the coming Saturday and Sunday. start_date and end_date are the first and last day of the event, written YYYY-MM-DD, and must fall between {config.event_window_back_days} day(s) before today and {config.event_window_ahead_days} days after today.

direction is "higher" if the event should raise sales and "lower" if it should reduce them. magnitude is small, moderate or large: your judgement of the size of the effect.

rationale is one short sentence, at most {config.rationale_max_chars} characters, saying why you chose this answer.

For no_event, set start_date and end_date to empty strings and direction and magnitude to "none"."""


class ClaudeInterpreter:
    """Interprets a note with the Anthropic API. One call per note, no tools; the answer is
    constrained with a JSON schema and then checked again by validate_interpretation."""

    def __init__(self, config, client=None, max_tokens=4096):
        self.model = config.interpreter_model
        self.version = self.model
        self.system_prompt = build_system_prompt(config)
        self.max_tokens = max_tokens
        self.client = client or anthropic.Anthropic()        # reads ANTHROPIC_API_KEY

    def label(self):
        return self.model

    def interpret(self, note_text, today):
        # Only the fixed instructions, today's date and the note leave this machine.
        message = (f"Today's date: {today.isoformat()} ({WEEKDAYS[today.weekday()].title()})\n"
                   f"Note: {note_text}")
        try:
            response = self.client.messages.create(
                model=self.model, max_tokens=self.max_tokens, system=self.system_prompt,
                messages=[{"role": "user", "content": message}],
                output_config={"format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
                               "effort": "low"})
        except anthropic.APIStatusError as error:
            raise ServiceUnavailable(f"API error {error.status_code}: {error.message}") from error
        except anthropic.APIConnectionError as error:
            raise ServiceUnavailable(f"could not reach the API: {error}") from error
        if response.stop_reason == "refusal":
            raise InvalidInterpretation("the model declined to answer")
        if response.stop_reason == "max_tokens":
            raise InvalidInterpretation("the answer was cut off")
        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            raise InvalidInterpretation("the reply had no text")
        try:
            return json.loads(text)
        except ValueError:
            raise InvalidInterpretation("the reply was not valid JSON") from None


def make_interpreter(config, environ=None):
    """The Claude interpreter if ANTHROPIC_API_KEY is set, otherwise the mock."""
    environ = os.environ if environ is None else environ
    if environ.get("ANTHROPIC_API_KEY", "").strip():
        return ClaudeInterpreter(config)
    return MockInterpreter()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default="data/deli.db")
    parser.add_argument("--confirm-synthetic", action="store_true",
                        help="confirm every proposed event as 'synthetic backfill'; for generated "
                             "history only, so the model has past events to learn from")
    args = parser.parse_args()
    load_dotenv()
    config = load_config()
    interpreter = make_interpreter(config)
    connection = connect(args.db)
    try:
        initialize(connection)
        counts = interpret_pending(connection, interpreter, config)
        confirmed = confirm_all_synthetic(connection) if args.confirm_synthetic else 0
        awaiting = connection.execute(
            "SELECT COUNT(*) FROM event_candidate WHERE status = 'proposed'").fetchone()[0]
    finally:
        connection.close()
    print(f"Interpreter: {interpreter.label()}"
          + (" (no ANTHROPIC_API_KEY set)" if isinstance(interpreter, MockInterpreter) else ""))
    print("Notes: " + ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in counts.items()))
    if args.confirm_synthetic:
        print(f"Confirmed {confirmed} events as 'synthetic backfill' (generated history only).")
    print(f"Events awaiting a manager's decision: {awaiting}")


if __name__ == "__main__":
    main()
