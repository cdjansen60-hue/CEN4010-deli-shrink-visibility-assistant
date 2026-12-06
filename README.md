# Deli Shrink Visibility Assistant

Caleb Jansen

Repository: https://github.com/cdjansen60-hue/CEN4010-deli-shrink-visibility-assistant

## Introduction

This repository is a prototype decision-support tool for a grocery deli, built for CEN 4010. From the deli's receiving, sales and discard records, plus holidays and events the manager confirms, it forecasts demand for each item and flags the lots most likely to expire unsold, ranked by how soon they expire. The manager reviews every flag and makes every ordering and rotation decision; the system never orders, rotates, discards or marks anything down. All data here is synthetic, produced by a generator in the repository. The problem, requirements and design are in the Solution Design Report in `docs/`.

## How it works

A daily batch pipeline of eight components, on the course's Data Intelligence pattern. Components exchange records through the database, so every number on the screen traces back to a stored record.

```mermaid
flowchart TD
    files["Daily files: receiving, sales, discards, notes"] --> C1["C1 Ingestion and validation"]
    C1 --> C2[("C2 Data store (SQLite)")]
    C2 --> C4["C4 Forecast: trained model plus a simple baseline"]
    C4 --> C5["C5 Lot risk engine: project, flag, rank"]
    C5 --> C2
    note["Manager types a note"] --> C3["C3 Event interpreter (language model or mock)"]
    C3 -->|"proposed event"| C2
    C2 <--> C7["C7 Review dashboard (Streamlit)"]
    C8["C8 Access control and audit"] --- C7
    C6["C6 Weekly calibration and patterns"] --- C2
```

- **Stock is tracked per lot**, since one item holds several expiration dates; sales are assumed to come from the oldest lot first.
- **A trained forecast runs beside a plain same-weekday average**, and the average is used whenever the model does not beat it on a backtest.
- **The language model only proposes events** from a manager's notes; nothing reaches a forecast until the manager confirms it. Without an API key, a rule-based stand-in reads notes and the page labels it "Mock interpreter".
- **Projected numbers are labeled** as estimates ("projected", "est."; tier 2 in the report), apart from recorded facts (tier 1).

All eight build steps in the report are implemented and tested. The report separates what was planned from what was built, and `docs/report-changes.md` lists each change building it required.

## Setup

Requires Python 3.13; package versions are pinned in `requirements.txt`. No API key is needed. From the repository root on Windows (PowerShell):

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On macOS or Linux, use `python3 -m venv .venv` and `.venv/bin/python` in place of `.venv\Scripts\python.exe` throughout. Calling `python -m` from the virtual environment avoids mixing up Python versions on machines that have several.

## Quick demo

```
.venv\Scripts\python.exe -m scripts.demo_setup --launch
```

This generates synthetic data, loads it, runs the engine once for each day of the last four weeks, creates two accounts, and starts the dashboard. It takes about two minutes (`--history-weeks 0` takes about 25 seconds, with an empty Reports tab). It holds back the last day of files in `data/generated/demo/next_day`, so the demo opens on data as of 2026-11-15. Sign in at http://localhost:8501 as `demo-manager` / `demo-password` (can do everything) or `demo-staff` / `demo-password` (read-only). The accounts exist only in `data/demo.db`, which is rebuilt each time.

**A successful daily run.** In use, one daily command loads the day's files, reads new notes, forecasts, runs the risk engine and updates the weekly calibration, logging each stage. It would be scheduled once a day (Task Scheduler or cron); the dashboard only reads its results. In a second terminal, load the held-back day:

```
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/generated/demo/next_day
```

Then reload the dashboard by pressing **R** on the page (switching tabs does not reload it). The date moves to Mon 2026-11-16, the Change column compares the two days, and a playoff-game note waits on Notes and events.

**A short tour:**

- **Overview** lists every lot with stock: on hand, projected to sell, projected left over at expiry (with a range), the change since the previous run, and whether it is flagged.
- **Flags** shows the lots at risk, ranked, with a reason. Opening one shows its basis: the lot, the forecast, the events used, and the stock-allocation assumption. The manager can mark it reviewed, dismiss it with a reason, or record an action taken elsewhere; nothing places an order.
- **Notes and events** opens on a calendar (green: confirmed event, yellow: waiting, star: holiday). Click a day to see it or write a note for it. Confirm the playoff-game note, then press Refresh forecasts: two flags clear, naming "Home game +27%" as the reason.
- **Reports** compares each week's projected leftovers with what was actually discarded, per item, and lists items over their discard threshold three weeks running.
- **Action log** shows what was recorded; `demo-staff` sees the same screens with no controls.

**A failed daily run.** A missing sales file, or a day with no new sales, stops the run and keeps the last good results. Try any of these, then press **R**:

```
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/generated/demo --simulate-failure ingest
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/generated/demo
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/incoming
```

These are a simulated failure (a test aid that changes no data), files already loaded ("no new sales data"), and a missing folder. A red banner then says the results are not current, which stage failed and why, and how old the results are, and the date reads "Last good data". Refresh forecasts clears it. Keep `--db data/demo.db`, or the command writes to a different database.

## Running it step by step

The same result without the demo setup:

```
.venv\Scripts\python.exe -m src.generate_data --items 40 --weeks 26 --seed 42 --out data/generated
.venv\Scripts\python.exe -m src.ingest --feeds data/generated --db data/deli.db
.venv\Scripts\python.exe -m src.interpreter --db data/deli.db --confirm-synthetic
.venv\Scripts\python.exe -m src.risk --db data/deli.db
.venv\Scripts\python.exe -m src.access add-user maria --name "Maria Lopez" --role manager
.venv\Scripts\python.exe -m streamlit run app.py
```

`--confirm-synthetic` confirms the generated events so the model has history to learn from; live events always go through a manager. The dashboard reads the database in `DELI_DB` (default `data/deli.db`). The schema does not migrate, so delete an old database after a schema change.

## Configuration

Thresholds and windows are in three commented YAML files: `data/pipeline_config.yaml` (forecast, flag threshold, calibration, and the model that reads notes), `data/generator_config.yaml` (the synthetic data), and `data/access_config.yaml` (the store and department the dashboard serves).

To read notes with a real language model, copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`. The file is ignored by git, and only a note's text and the date are sent.

## Testing

```
.venv\Scripts\python.exe -m pytest
```

The suite takes several minutes. No test can reach the API: tests remove the key, never read `.env`, and cannot build a real client. Each evidence item in the report has its tests:

| Evidence | What it checks | Where |
|---|---|---|
| E1, E2 | Two-line delivery is two lots; missing sales days are gaps, never zeros | `tests/test_ingest.py` |
| E3 | Flags and ranking for the hand-calculated scenarios S1 and S2 | `tests/test_risk.py` |
| E4 | Model error beside the baseline's; baseline used when the model loses | `tests/test_backtest.py` |
| E5 | An unconfirmed event changes nothing | `tests/test_events_e5.py` |
| E6 | Interpreter scoring (mock in tests; real model once, 100% on 36 notes) | `tests/test_eval_interpreter.py` |
| E7 | Review, dismissal and action are logged; nothing is executed | `tests/test_review.py` |
| E8 | Weekly projected against discarded, and a three-week pattern | `tests/test_calibration.py` |
| E9 | A forced failure shows the stale banner | `tests/test_pipeline.py` |
| E10 | Unauthorized users denied; no employee ID in any output | `tests/test_access.py`, `tests/test_dashboard_privacy.py` |
| E11 | 500 items in 30 minutes (measured: 57 seconds) | `scripts/time_pipeline.py` |
| E12–E14 | 25 flags in one list; each flag traceable; every estimate labeled | `tests/test_app.py`, `tests/test_views.py` |

Outside the suite: `scripts.check_effects` and `scripts.check_event_benefit` report on the forecast, `scripts.eval_interpreter --data <folder> [--real]` scores an interpreter (`--real` uses the API, at a small cost), and `scripts.time_pipeline --items 500` times a daily run.

## Sample data and privacy

The generator writes `items.csv`, `receiving.csv`, `sales.csv`, `discards.csv` and `notes.csv`, plus a `truth/` folder of the injected effects that only tests read. The discard feed carries an employee ID, as real scan logs do; ingestion drops it, and a test checks it appears nowhere. Formats are in `docs/synthetic-data-spec.md`. Do not commit real store data, credentials or `.env`.

## Known limitations

- **The model learns an effect only from enough examples** (about 20 item-days); an unseen holiday is forecast as an ordinary day.
- **Events help only once confirmed.** A forecast or order made earlier does not include them.
- **Interpreter accuracy is measured on generated notes only.** The real model scored 100% on 36 templated notes; real managers' notes will be messier.
- **Per-lot stock is an estimate**, assuming the oldest lot sells first.
- **The flag's range is approximate**, not an exact 80% interval.
- **Records cannot be corrected**; an exception can only be marked resolved.
- **Sign-in is basic**: no lockout, password reset or single sign-on, and one store and department.
- **Scope:** no ordering, point-of-sale or pricing integration, no weather feed, no real-time processing.

## AI assistance

Most of the code was drafted with Claude Code, then run, tested and reviewed before it was kept; I made the design decisions. `docs/AI_ASSISTANCE.md` records each use: what was proposed, what I decided, and the validation actually run.

## Repository layout

```
app.py      the Streamlit dashboard (the rules live in src/)
src/        ingestion, stock, forecasts, risk engine, interpreter, pipeline, access, review, views
scripts/    demo setup, timing and evaluation scripts
tests/      the test suite
data/       the three config files (generated data and databases are ignored by git)
docs/       the Solution Design Report, a design draft per build step, the AI log, report changes
```

Released under the MIT License (`LICENSE`). `CONTRIBUTING.md` covers tests and scope: changes that order, mark down, rotate or discard stock are out of scope.
