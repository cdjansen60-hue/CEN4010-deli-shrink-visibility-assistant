"""Build a ready-to-view demo: generate data, load it, run the engine, create two accounts.

    python -m scripts.demo_setup [--launch] [--db data/demo.db] [--items 40] [--weeks 26] [--seed 42]
                                 [--history-weeks 4]

It takes about two minutes. Most of that is the engine running once for every day of the last four
weeks (about 30 runs), which the weekly calibration report needs: it compares what was discarded
with what earlier runs projected. Use --history-weeks 0 for a quick build (about 25 seconds) with an
empty calibration report.

It does what the setup commands in CLAUDE.md do, in one step, on generated (synthetic) data:
generate the feeds, load them, have the mock interpreter read the notes, confirm the past events
(as "synthetic backfill", so the model has history to learn from), run the engine for each day
of the last few weeks and then for the as-of day (so the page has a previous run to compare with
and completed weeks to calibrate),
and create a manager and a staff account.

The last day of generated files (everything dated on or after the last sales day) is held back in
`data/generated/demo/next_day`, so the demo can show a successful daily run: running the daily
command on that folder loads "today's files", moves the data date forward a day, brings in a note
waiting for a manager's decision, and calibrates the week that just ended.

It always uses the mock interpreter, so it never calls the Anthropic API or costs anything. It
rebuilds only the demo database (a file whose name contains "demo"); any other path needs --force.
The accounts are for this demo database only.
"""
from __future__ import annotations

import argparse
import csv
import shutil
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

from src.access import add_user, load_access_config
from src.db import connect
from src.generate_data import generate
from src.ingest import load_all
from src.interpreter import MockInterpreter, interpret_pending
from src.notes import SYNTHETIC_DECIDER, confirm
from src.pipeline_config import load_config
from src.pipeline import run_pipeline

ROOT = Path(__file__).resolve().parent.parent
DEMO_DB = ROOT / "data" / "demo.db"
DEMO_FEEDS = ROOT / "data" / "generated" / "demo"       # data/generated/ is gitignored
NEXT_DAY = "next_day"              # the held-back last day, inside the demo's feeds folder
DATE_COLUMN = {"receiving.csv": "delivery_date", "sales.csv": "sale_date",
               "discards.csv": "discard_date", "notes.csv": "note_date"}
DEMO_PASSWORD = "demo-password"
DEMO_HISTORY_WEEKS = 4             # weeks of daily runs before the as-of date, for the calibration report
DEMO_USERS = (("demo-manager", "Demo Manager", "manager"), ("demo-staff", "Demo Staff", "staff"))


class DemoError(Exception):
    """The demo could not be built, with a reason that is safe to show."""


def prepare_db(db_path, force=False):
    """Remove the old database so the demo starts clean. Only a demo database is removed unless
    force is given, so a real database is never deleted by accident."""
    db_path = Path(db_path)
    if db_path.exists():
        if "demo" not in db_path.name and not force:
            raise DemoError(f"{db_path} is not a demo database; pass --force to replace it")
        db_path.unlink()
    for suffix in ("-wal", "-shm", "-journal"):
        leftover = Path(str(db_path) + suffix)
        if leftover.exists():
            leftover.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)


def confirm_past_events(connection, as_of):
    """Confirm every proposed event whose note was written before the as-of day, as 'synthetic
    backfill' on the note's own date. Events from the as-of day stay proposed for a person.
    Returns (confirmed, left waiting)."""
    rows = connection.execute(
        "SELECT event_candidate.id, note.note_date FROM event_candidate "
        "JOIN note ON note.note_id = event_candidate.note_id "
        "WHERE event_candidate.status = 'proposed' ORDER BY event_candidate.id").fetchall()
    confirmed = 0
    for candidate_id, note_date in rows:
        if dt.date.fromisoformat(note_date) < as_of:
            confirm(connection, candidate_id, SYNTHETIC_DECIDER, f"{note_date}T09:00:00+00:00")
            confirmed += 1
    return confirmed, len(rows) - confirmed


def _valid_date(text):
    try:
        return dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def hold_back_last_day(feeds_dir):
    """Move every row dated on or after the last sales day into feeds_dir/next_day (with a copy of
    items.csv), so the daily command can load it later as the day's files. Returns the folder and
    the first held-back date."""
    feeds_dir = Path(feeds_dir)
    with open(feeds_dir / "sales.csv", newline="", encoding="utf-8") as sales:
        cutoff = max(day for day in (_valid_date(row["sale_date"]) for row in csv.DictReader(sales)) if day)
    next_dir = feeds_dir / NEXT_DAY
    if next_dir.exists():
        shutil.rmtree(next_dir)
    next_dir.mkdir(parents=True)
    shutil.copy(feeds_dir / "items.csv", next_dir / "items.csv")
    for name, column in DATE_COLUMN.items():
        path = feeds_dir / name
        if not path.exists():
            continue
        with open(path, newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            fields, rows = reader.fieldnames, list(reader)
        later = [_valid_date(row[column]) is not None and _valid_date(row[column]) >= cutoff
                 for row in rows]                  # a malformed date stays with the history
        for target, keep in ((path, [r for r, late in zip(rows, later) if not late]),
                             (next_dir / name, [r for r, late in zip(rows, later) if late])):
            with open(target, "w", newline="", encoding="utf-8") as out:
                writer = csv.DictWriter(out, fieldnames=fields)
                writer.writeheader()
                writer.writerows(keep)
    return next_dir, cutoff


def build_demo(db_path=DEMO_DB, feeds_dir=DEMO_FEEDS, n_items=40, weeks=26, seed=42,
               previous_run=True, force=False, log=print, history_weeks=DEMO_HISTORY_WEEKS,
               hold_back_day=True):
    """Build the demo database and return a summary dict."""
    config = load_config()
    access_config = load_access_config()
    prepare_db(db_path, force)

    log(f"1/5 Generating synthetic feeds ({n_items} items, {weeks} weeks, seed {seed})...")
    generate(feeds_dir, n_items=n_items, weeks=weeks, seed=seed)
    next_dir = None
    if hold_back_day:
        next_dir, _ = hold_back_last_day(feeds_dir)
    log("2/5 Loading them into the database" + (" (all but the last day)..." if next_dir else "..."))
    load_all(feeds_dir, db_path)

    connection = connect(db_path)
    try:
        log("3/5 Reading the notes with the mock interpreter and confirming past events...")
        interpret_pending(connection, MockInterpreter(), config)
        as_of = dt.date.fromisoformat(connection.execute(
            "SELECT MAX(sale_date) FROM sales_daily").fetchone()[0]) + dt.timedelta(days=1)
        confirmed, waiting = confirm_past_events(connection, as_of)

        history_days = 7 * history_weeks + 1 if history_weeks else (1 if previous_run else 0)
        log(f"4/5 Running the forecast and risk engine for {history_days + 1} days"
            + (" (this is the slow part, about two minutes)..." if history_weeks else "..."))
        for back in range(history_days, -1, -1):           # each day through the pipeline, so the
            outcome = run_pipeline(connection, config, as_of=as_of - dt.timedelta(days=back),
                                   origin="demo")             # run log is filled in too
            if outcome.status != "ok" or outcome.failed_stage:
                raise DemoError(f"the run for {as_of - dt.timedelta(days=back)} failed at "
                                f"{outcome.failed_stage}: {outcome.reason}")
        result = outcome.run
        calibrated = connection.execute("SELECT COUNT(*) FROM calibration_week").fetchone()[0]

        log("5/5 Creating the demo accounts...")
        for username, name, role in DEMO_USERS:
            add_user(connection, username, name, DEMO_PASSWORD, role, access_config.store_id,
                     access_config.department)
        lots = connection.execute("SELECT COUNT(*) FROM lot_projection WHERE run_id = ?",
                                  (result.run_id,)).fetchone()[0]
    finally:
        connection.close()
    return dict(db=Path(db_path), as_of=as_of, run_id=result.run_id, lots=lots,
                flags=len(result.flags), forecast_source=result.forecast_source,
                events_confirmed=confirmed, events_waiting=waiting, calibrated_weeks=calibrated,
                next_day=next_dir)


def describe(summary):
    db = summary["db"]
    return "\n".join([
        "",
        f"Demo ready: data as of {summary['as_of']}, {summary['lots']} lots with stock, "
        f"{summary['flags']} flagged ({summary['forecast_source']} forecast).",
        f"{summary['events_confirmed']} past events were confirmed as 'synthetic backfill'; "
        f"{summary['events_waiting']} event note(s) waiting for a manager on the Notes and events tab.",
        f"{summary['calibrated_weeks']} completed weeks are calibrated on the Reports tab.",
        *([f"The last day's files are held back in {summary['next_day']}. To load them as today's files",
           "(a successful daily run), in a second terminal:",
           f"  python -m src.pipeline --db \"{db}\" --feeds \"{summary['next_day']}\""]
          if summary.get("next_day") else []),
        "",
        "Sign in with (demo accounts, for this demo database only):",
        f"  manager  {DEMO_USERS[0][0]} / {DEMO_PASSWORD}   (can review, confirm events, refresh)",
        f"  staff    {DEMO_USERS[1][0]} / {DEMO_PASSWORD}   (read-only)",
        "",
        "To start the dashboard:",
        f"  PowerShell:  $env:DELI_DB = \"{db}\"; python -m streamlit run app.py",
        f"  bash:        DELI_DB=\"{db}\" python -m streamlit run app.py",
        "or rerun this command with --launch.",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default=str(DEMO_DB), help="the demo database (rebuilt each time)")
    parser.add_argument("--items", type=int, default=40)
    parser.add_argument("--weeks", type=int, default=26)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--history-weeks", type=int, default=DEMO_HISTORY_WEEKS,
                        help="weeks of daily runs before the last day, for the calibration report "
                             "(each week adds about 25 seconds; 0 for a quick build)")
    parser.add_argument("--no-previous-run", action="store_true",
                        help="run the engine once, so there is nothing to compare with")
    parser.add_argument("--force", action="store_true",
                        help="allow replacing a database whose name does not contain 'demo'")
    parser.add_argument("--launch", action="store_true", help="start the dashboard when done")
    args = parser.parse_args()
    if args.history_weeks:
        print(f"Building the demo. This takes about two minutes: the engine runs once for each day "
              f"of the last {args.history_weeks} weeks so the Reports tab has weeks to calibrate.")
    try:
        summary = build_demo(args.db, DEMO_FEEDS, args.items, args.weeks, args.seed,
                             previous_run=not args.no_previous_run, force=args.force,
                             history_weeks=args.history_weeks)
    except DemoError as error:
        raise SystemExit(f"Demo not built: {error}")
    print(describe(summary))
    if args.launch:
        print("\nStarting the dashboard (press Ctrl+C to stop)...")
        environment = dict(os.environ, DELI_DB=str(summary["db"]))
        subprocess.run([sys.executable, "-m", "streamlit", "run", str(ROOT / "app.py")],
                       env=environment, cwd=ROOT, check=False)


if __name__ == "__main__":
    main()
