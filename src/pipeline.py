"""The daily pipeline and its run log (report 7.3 control logic, K6, NFR-1, NFR-7).

    python -m src.pipeline --feeds data/incoming --db data/deli.db [--simulate-failure STAGE]

Stages, in order: ingest the day's files, interpret pending notes, forecast and run the risk engine,
then the weekly calibration. Every run and every stage is logged with its status, times and a short
detail, in `pipeline_run` and `pipeline_stage`.

What stops what (design draft step 8, D2 and D4):
- ingest: a missing or rejected sales file, or no sales newer than before, stops the run, since the
  as-of date cannot move forward. A bad row or a missing notes file does not (they are exceptions).
- interpret: a failure is logged and the run goes on; only confirmed events reach the forecast.
- forecast and risk: a failure writes nothing and stops the run; the last good results stay.
- calibrate: a failure is logged but the run is still ok, since the flags were written.

`--simulate-failure STAGE` makes one stage fail on purpose, to show the stale banner (E9). It is a
test aid: it changes no data and is recorded as "simulated failure".

Scheduling is left to the operating system: run this once a day after the files arrive (Windows
Task Scheduler, or cron).
"""
from __future__ import annotations

import argparse
import datetime as dt
import time
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from src.calibration import calibrate
from src.db import connect, initialize, now_text
from src.ingest import load_all
from src.interpreter import interpret_pending, make_interpreter
from src.pipeline_config import load_config
from src.risk import run_risk

INGEST, INTERPRET, FORECAST_RISK, CALIBRATE = "ingest", "interpret", "forecast_risk", "calibrate"
STAGES = (INGEST, INTERPRET, FORECAST_RISK, CALIBRATE)
STAGE_NAMES = {INGEST: "ingest", INTERPRET: "interpret notes", FORECAST_RISK: "forecast and risk",
               CALIBRATE: "weekly calibration"}
SIMULATED = "simulated failure"
NO_NEW_DATA = object()             # what the ingest stage returns when no new sales arrived


class SimulatedFailure(Exception):
    """Raised by a stage asked to fail with --simulate-failure."""


class StageFailed(Exception):
    """A stage that later stages depend on failed; the message says why."""


@dataclass
class PipelineResult:
    pipeline_run_id: int
    status: str                          # ok, failed, no_new_data
    failed_stage: str | None
    reason: str
    run: object = None                   # the RunResult, when forecast and risk ran
    stages: dict = field(default_factory=dict)      # stage -> status


def _last_sale(connection):
    value = connection.execute("SELECT MAX(sale_date) FROM sales_daily").fetchone()[0]
    return dt.date.fromisoformat(value) if value else None


def _db_path(connection):
    return connection.execute("PRAGMA database_list").fetchone()[2]


def _ingest(connection, feeds_dir):
    before = _last_sale(connection)
    summary = load_all(feeds_dir, _db_path(connection))
    sales = summary["sales"]
    if sales["status"] == "rejected":
        raise StageFailed(f"the sales file was rejected: {sales.get('reason', '')} (looked in {feeds_dir})")
    after = _last_sale(connection)
    loaded = sum(part.get("rows_loaded", 0) for part in summary.values() if isinstance(part, dict))
    detail = f"{loaded} rows loaded; sales through {after}"
    if after is None or (before is not None and after <= before):
        return detail, True                 # nothing new: the run stops as no_new_data
    return detail, False


def run_pipeline(connection, config, *, feeds_dir=None, interpreter=None, as_of=None,
                 simulate=None, origin="daily"):
    """Run the stages that apply and log them. ingest runs when feeds_dir is given, interpret when
    an interpreter is given; forecast and risk, and calibrate, always run unless something stops
    them. Returns a PipelineResult; never raises for a stage failure."""
    if simulate is not None and simulate not in STAGES:
        raise ValueError(f"--simulate-failure must be one of {', '.join(STAGES)}")
    initialize(connection)
    with connection:
        pipeline_id = connection.execute(
            "INSERT INTO pipeline_run (origin, started_at, status) VALUES (?, ?, 'running')",
            (origin, now_text())).lastrowid
    result = PipelineResult(pipeline_id, "ok", None, "")
    planned = [stage for stage, wanted in ((INGEST, feeds_dir is not None),
                                           (INTERPRET, interpreter is not None),
                                           (FORECAST_RISK, True), (CALIBRATE, True)) if wanted]
    stop = False
    for stage in planned:
        if stop:
            _log_stage(connection, pipeline_id, stage, "not_run")
            result.stages[stage] = "not_run"
            continue
        started, clock = now_text(), time.perf_counter()
        try:
            if simulate == stage:
                raise SimulatedFailure(SIMULATED)
            detail = _run_stage(stage, connection, config, feeds_dir, interpreter, as_of, result)
        except Exception as error:                  # noqa: BLE001 - every failure is logged
            reason = str(error) if isinstance(error, (SimulatedFailure, StageFailed)) else \
                f"{type(error).__name__}: {error}"
            connection.rollback()
            _log_stage(connection, pipeline_id, stage, "failed", started, clock, reason)
            result.stages[stage] = "failed"
            if stage != INTERPRET and result.failed_stage is None:
                result.failed_stage, result.reason = stage, reason
            if stage in (INGEST, FORECAST_RISK):
                result.status, stop = "failed", True
            continue
        if detail == NO_NEW_DATA:
            _log_stage(connection, pipeline_id, stage, "ok", started, clock, "no new sales data")
            result.stages[stage] = "ok"
            result.status, result.reason, stop = "no_new_data", "no new sales data arrived", True
            continue
        _log_stage(connection, pipeline_id, stage, "ok", started, clock, detail)
        result.stages[stage] = "ok"
    with connection:
        connection.execute(
            "UPDATE pipeline_run SET finished_at = ?, as_of = ?, status = ?, failed_stage = ?, "
            "reason = ?, run_id = ? WHERE id = ?",
            (now_text(), result.run.as_of.isoformat() if result.run else None, result.status,
             result.failed_stage, result.reason, result.run.run_id if result.run else None,
             pipeline_id))
    return result



def _run_stage(stage, connection, config, feeds_dir, interpreter, as_of, result):
    if stage == INGEST:
        detail, nothing_new = _ingest(connection, Path(feeds_dir))
        return NO_NEW_DATA if nothing_new else detail
    if stage == INTERPRET:
        counts = interpret_pending(connection, interpreter, config)
        return ", ".join(f"{n} {name.replace('_', ' ')}" for name, n in counts.items())
    if stage == FORECAST_RISK:
        result.run = run_risk(connection, config, as_of=as_of)
        return (f"run {result.run.run_id}, as of {result.run.as_of}, {len(result.run.flags)} flags, "
                f"{result.run.forecast_source} forecast")
    if result.run is None:
        raise StageFailed("no results to calibrate")
    weeks = calibrate(connection, result.run.as_of, config)
    return f"{len(weeks)} week(s) calibrated"


def _log_stage(connection, pipeline_id, stage, status, started=None, clock=None, detail=""):
    with connection:
        connection.execute(
            "INSERT INTO pipeline_stage (pipeline_run_id, stage, status, started_at, finished_at, "
            "seconds, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (pipeline_id, stage, status, started, now_text() if started else None,
             round(time.perf_counter() - clock, 3) if clock is not None else None, str(detail)[:500]))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--feeds", type=Path, default=Path("data/generated"))
    parser.add_argument("--db", type=Path, default=Path("data/deli.db"))
    parser.add_argument("--simulate-failure", choices=STAGES, default=None,
                        help="test aid: make this stage fail on purpose to see the stale banner "
                             "(E9); changes no data")
    args = parser.parse_args()
    load_dotenv()
    config = load_config()
    connection = connect(args.db)
    try:
        result = run_pipeline(connection, config, feeds_dir=args.feeds,
                              interpreter=make_interpreter(config), simulate=args.simulate_failure)
        rows = connection.execute("SELECT stage, status, seconds, detail FROM pipeline_stage "
                                  "WHERE pipeline_run_id = ? ORDER BY rowid", (result.pipeline_run_id,)).fetchall()
    finally:
        connection.close()
    for stage, status, seconds, detail in rows:
        print(f"{STAGE_NAMES[stage]:<20} {status:<8} {'' if seconds is None else f'{seconds:6.1f}s'}  {detail}")
    print(f"Pipeline run {result.pipeline_run_id}: {result.status}"
          + (f" at {STAGE_NAMES[result.failed_stage]}: {result.reason}" if result.failed_stage else
             f" ({result.reason})" if result.reason else ""))
    raise SystemExit(0 if result.status == "ok" else 1)


if __name__ == "__main__":
    main()
