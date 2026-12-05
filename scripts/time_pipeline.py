"""Time one daily pipeline run over a generated store (evidence E11, NFR-1: 500 items in 30 minutes).

    python -m scripts.time_pipeline [--items 500] [--weeks 26] [--seed 42] [--out data/generated/timing]

It generates the store's files, then runs the daily command's stages once on a fresh database
(ingest, interpret notes with the mock interpreter, forecast and risk with the weekly backtest, which
is the slowest case, and calibration) and prints each stage's time from the run log against the
30-minute limit. It never calls the Anthropic API. It is not part of the test suite: at 500 items it
takes a minute or two.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from src.db import connect
from src.generate_data import generate
from src.interpreter import MockInterpreter
from src.pipeline import STAGE_NAMES, run_pipeline
from src.pipeline_config import load_config

LIMIT_SECONDS = 30 * 60
ROOT = Path(__file__).resolve().parent.parent


def time_pipeline(n_items, weeks, seed, out_dir, config=None):
    """Returns (stage rows [(stage, status, seconds, detail)], generate seconds, pipeline status)."""
    out_dir = Path(out_dir)
    db_path = out_dir / "timing.db"
    if db_path.exists():
        db_path.unlink()
    clock = time.perf_counter()
    generate(out_dir / "feeds", n_items=n_items, weeks=weeks, seed=seed)
    generated = time.perf_counter() - clock
    connection = connect(db_path)
    try:
        result = run_pipeline(connection, config or load_config(), feeds_dir=out_dir / "feeds",
                              interpreter=MockInterpreter(), origin="timing")
        rows = connection.execute("SELECT stage, status, seconds, detail FROM pipeline_stage "
                                  "WHERE pipeline_run_id = ? ORDER BY rowid", (result.pipeline_run_id,)).fetchall()
    finally:
        connection.close()
    return rows, generated, result.status


def report(rows, generated, status, n_items):
    total = sum(seconds or 0 for _, _, seconds, _ in rows)
    lines = [f"Generating the files for {n_items} items: {generated:.1f} s (not part of the daily run)"]
    lines += [f"  {STAGE_NAMES[stage]:<20} {status_:<8} {seconds or 0:7.1f} s  {detail}"
              for stage, status_, seconds, detail in rows]
    verdict = "within" if status == "ok" and total <= LIMIT_SECONDS else "NOT within"
    lines.append(f"Daily run: {total:.1f} s ({total / 60:.1f} min), {verdict} the 30-minute limit "
                 f"(NFR-1); pipeline status {status}.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--items", type=int, default=500)
    parser.add_argument("--weeks", type=int, default=26)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "generated" / "timing")
    args = parser.parse_args()
    rows, generated, status = time_pipeline(args.items, args.weeks, args.seed, args.out)
    print(report(rows, generated, status, args.items))


if __name__ == "__main__":
    main()
