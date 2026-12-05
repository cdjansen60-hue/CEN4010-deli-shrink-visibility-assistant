"""E6: score an event interpreter on the generated notes (schema-valid rate, event-type accuracy).

This reads truth/, which the pipeline must never do, so it lives in scripts/, not src/.

Every note is scored. The right answer for a real event is its type; for a non-event or an
ambiguous note it is no_event (nothing should enter the forecast on a guess). A note with no
valid answer after one retry counts as wrong. The report names the interpreter that produced
the numbers: the mock is rule-based and written from wordings like the generator's, so its
scores show that the pipeline works, not how well the real interpreter reads notes.

Usage (from the repo root):
    python -m scripts.eval_interpreter --data data/generated
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
from pathlib import Path

from dotenv import load_dotenv

from src.interpreter import ClaudeInterpreter, MockInterpreter, interpret_note, label
from src.notes import NO_EVENT
from src.pipeline_config import load_config

VALID_TARGET = 0.95            # report 8.2, E6: initial targets
ACCURACY_TARGET = 0.85


def read(path):
    with open(path, newline="", encoding="utf-8") as csv_file:
        return list(csv.DictReader(csv_file))


def load_notes_and_truth(data_dir):
    data_dir = Path(data_dir)
    truth = {row["note_id"]: row for row in read(data_dir / "truth" / "events_truth.csv")}
    return read(data_dir / "notes.csv"), truth


def evaluate(notes, truth, interpreter, config):
    """Run the interpreter over the notes. Returns the counts and rates as a dict."""
    total = valid_first = valid_final = unavailable = correct = 0
    event_notes = event_correct = other_notes = other_correct = dated = dated_right = 0
    mistakes = []
    for note in notes:
        today = dt.date.fromisoformat(note["note_date"])
        answer = truth[note["note_id"]]
        expected = answer["event_type"] if answer["label"] == "event" else NO_EVENT
        outcome = interpret_note(interpreter, note["note_text"], today, config)
        total += 1
        if outcome.unavailable:
            unavailable += 1
        if outcome.interpretation:
            valid_final += 1
            valid_first += outcome.attempts == 1
        predicted = outcome.interpretation.event_type if outcome.interpretation else None
        right = predicted == expected
        correct += right
        if expected == NO_EVENT:
            other_notes += 1
            other_correct += right
        else:
            event_notes += 1
            event_correct += right
            if right:
                dated += 1
                dated_right += (outcome.interpretation.start_date <= dt.date.fromisoformat(
                    answer["event_date"]) <= outcome.interpretation.end_date)
        if not right:
            mistakes.append((note["note_id"], note["note_text"], expected, predicted))
    rate = lambda part, whole: part / whole if whole else None      # noqa: E731
    return dict(notes=total, valid_first_attempt=rate(valid_first, total),
                valid_after_retry=rate(valid_final, total), unavailable=unavailable,
                type_accuracy=rate(correct, total),
                event_accuracy=rate(event_correct, event_notes), event_notes=event_notes,
                no_event_accuracy=rate(other_correct, other_notes), no_event_notes=other_notes,
                date_accuracy=rate(dated_right, dated), mistakes=mistakes)


def format_report(metrics, interpreter_label, is_mock):
    def pct(value):
        return "n/a" if value is None else f"{value:.1%}"

    def verdict(value, target):
        return "meets" if value is not None and value >= target else "BELOW"
    lines = [
        f"E6 on {metrics['notes']} notes, interpreter: {interpreter_label}",
        f"  schema-valid, first attempt   {pct(metrics['valid_first_attempt'])}",
        f"  schema-valid, after one retry {pct(metrics['valid_after_retry'])}  "
        f"({verdict(metrics['valid_after_retry'], VALID_TARGET)} the {VALID_TARGET:.0%} target)",
        f"  event-type accuracy           {pct(metrics['type_accuracy'])}  "
        f"({verdict(metrics['type_accuracy'], ACCURACY_TARGET)} the {ACCURACY_TARGET:.0%} target)",
        f"    real events ({metrics['event_notes']})            {pct(metrics['event_accuracy'])}",
        f"    non-events and ambiguous ({metrics['no_event_notes']}) {pct(metrics['no_event_accuracy'])}",
        f"  event day inside the answer's dates (right type only)  {pct(metrics['date_accuracy'])}"]
    if metrics["unavailable"]:
        lines.append(f"  service unavailable for {metrics['unavailable']} notes")
    for note_id, text, expected, predicted in metrics["mistakes"]:
        lines.append(f"  wrong: {note_id} {text!r} expected {expected}, got {predicted}")
    if is_mock:
        lines.append("  These numbers are from the mock, which follows the generator's wordings. "
                     "They do not measure the real interpreter.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data/generated"))
    parser.add_argument("--real", action="store_true",
                        help="use the Claude API instead of the mock (needs ANTHROPIC_API_KEY; "
                             "one paid call per note, sending only the synthetic note and date)")
    args = parser.parse_args()
    config = load_config()
    notes, truth = load_notes_and_truth(args.data)
    if args.real:
        load_dotenv()
        if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
            raise SystemExit("--real needs ANTHROPIC_API_KEY (set it in the environment or .env)")
        interpreter = ClaudeInterpreter(config)
        print(f"Calling the Claude API ({interpreter.model}) once per note for {len(notes)} notes.")
    else:
        interpreter = MockInterpreter()
    metrics = evaluate(notes, truth, interpreter, config)
    print(format_report(metrics, label(interpreter.version), is_mock=not args.real))


if __name__ == "__main__":
    main()
