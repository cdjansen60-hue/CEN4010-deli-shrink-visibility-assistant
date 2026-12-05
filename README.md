# Deli Shrink Visibility Assistant

Caleb Jansen

Repository: https://github.com/cdjansen60-hue/CEN4010-deli-shrink-visibility-assistant

## Introduction

A grocery deli sells almost nothing with a long shelf life, yet its physical inventory count happens only once a quarter. Spoiled and expired product is scanned into a discard log every day, but nobody analyzes that log, and nothing projects which lots will spoil next. As a result, the deli manager, who also places the next order, decides on a picture of shrink that can be up to three months old, and often without knowing about an event that is about to change demand. I came to this problem through my own grocery-store work and through a family member who works in a deli now, and the full account is in the Solution Design Report in `docs/`.

This prototype is a decision-support tool, not an automated one. From data the deli already produces (receiving by lot, daily sales, and the discard log) plus holidays and events the manager confirms, it forecasts demand for each item, projects how much of each lot will be left on its expiration date, and flags the lots most likely to expire unsold, ranked by how soon they expire. The manager reviews every flag and keeps every ordering and rotation decision. The system never orders, rotates, discards, or marks anything down, and it never suggests a markdown.

All data in this repository is synthetic. A generator produces a deli's receiving, sales, discard, and note files with known effects built in (weekday patterns, holidays, events), which is what makes it possible to check that the forecast actually recovers them. Real store data was not authorized for this project and is not used anywhere.

## How it works

The design is a daily batch pipeline of eight components, built on the Data Intelligence pattern from the course. Files come in, are checked, and are stored; a forecast and a risk engine turn them into flags; and a dashboard lets the manager read, question, and act on those flags. Every component passes its records through the database rather than calling the others directly, so any number on the screen can be traced back to the stored record that produced it.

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

Three decisions shape most of what the system does. First, stock is tracked per lot (one delivery line is one lot) because a single item usually holds several expiration dates at once, and sales are assumed to come from the oldest lot first. Second, a trained forecast always runs beside a plain same-weekday average, and the average is used whenever the trained model does not beat it on a backtest, so the more complicated component has to earn its place. Third, the only part that uses a language model is reading a manager's free-text note, and what it returns is a proposal: it has no effect on any forecast until the manager confirms it, so a model's reading of a note never changes a number unreviewed. When no API key is set, a rule-based stand-in reads the notes instead, and the dashboard labels it "Mock interpreter" wherever it appears.

Everything the system projects is labeled as an estimate and kept visibly apart from what was recorded. In the Solution Design Report these are tier 2 (projected) and tier 1 (recorded), and the dashboard marks projected columns with "projected" or "est." and explains the terms once above each table.

## What is implemented

All eight steps of the build order in the report are implemented and tested: the synthetic data generator, ingestion and the exception queue, the baseline forecast and the lot risk engine, the trained forecast and its backtest, the event interpreter with its confirmation gate, the review dashboard with accounts, roles, and an audit log, the weekly calibration and recurring-pattern report on its Reports tab, and the daily pipeline command with its run log, the banner that marks results as stale after a failed run, and a timing of a 500-item run. The Solution Design Report separates what was planned from what was built, and `docs/report-changes.md` lists each place where building it changed the plan.

## Prerequisites

Python 3.13 is what the project was written and tested on, and the packages in `requirements.txt` are pinned to versions that work with it. Nothing else needs to be installed, and no API key is required: without one, the event interpreter runs in its mock mode. If a computer has several Python versions, as mine does, it matters that the same one runs `pip` and `streamlit`, which is why the commands below call `python -m` explicitly from a virtual environment.

## Setup

From the repository root, create a virtual environment and install the packages. On Windows (PowerShell):

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On macOS or Linux:

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

The remaining commands in this file use the Windows form of the path, `.venv\Scripts\python.exe`. On macOS or Linux, use `.venv/bin/python` in its place.

## Quick demo

The fastest way to see the prototype is the demo setup, which does in one step what the manual commands further down do separately. It generates synthetic data, loads it, reads the notes with the mock interpreter, runs the forecast and risk engine once for each day of the last four weeks (so the Reports tab has completed weeks to calibrate and there is a previous run to compare against), and creates two accounts. It holds back the last day of files (sales, deliveries, discards and notes dated 2026-11-15 or later) in `data/generated/demo/next_day`, so the demo opens on data as of 2026-11-15 and the first step below is a real daily run. It takes about two minutes, almost all of it in those daily runs; `--history-weeks 0` builds in about 25 seconds with an empty Reports tab, and `--launch` starts the dashboard when it finishes.

```
.venv\Scripts\python.exe -m scripts.demo_setup --launch
```

Then sign in at http://localhost:8501 with `demo-manager` and `demo-password`, a manager who can do everything, or `demo-staff` and `demo-password`, who can read but not change anything. These accounts exist only in the demo database (`data/demo.db`), which the command rebuilds each time. It will not replace a database whose name does not contain "demo" unless `--force` is given, so it cannot overwrite real work by accident.

**First, a successful daily run.** The dashboard never runs the daily command itself; it reads the same database the command writes to. With the dashboard open, run the daily command in a second terminal in the repository folder, on the held-back day:

```
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/generated/demo/next_day
```

It prints each stage: the files load, the day's note is read, the forecast and risk engine run, and the week that just ended is calibrated, ending in "Pipeline run …: ok". Then make the dashboard reload: click on an empty part of the page and press **R**, or choose Rerun from the ⋮ menu at the top right. It does not update on its own, and switching tabs does not reload it. The large date then moves from Sun 2026-11-15 to Mon 2026-11-16, the Change column compares the two days, and a note about a playoff game is now waiting on Notes and events.

A short path through the dashboard then shows most of what it does:

- **Overview** is the landing page. It lists every lot with stock, soonest expiration first, with what is on hand, what is projected to sell, what is projected to be left over at expiry (with a likely range), how that changed since the previous run, and either "Flagged" or the reason a lot has no projection. A lot that is not flagged names its own threshold, because the threshold is the larger of one selling unit and 10% of what the lot received, so the same leftover can be fine for one lot and flagged for another.
- **Flags** shows only the lots at risk, ranked, with a one-line reason and the events or holidays that move the forecast, which appear once an event has been confirmed (see the next item). Choosing a flag opens its basis: the lot record, the day-by-day forecast with its interval, the context that was used, and the stock-allocation assumption. As the manager, mark it reviewed, dismiss it with a reason, or record an action you took outside the system. Nothing here places an order.
- **Notes and events** opens on a calendar. Each day with a confirmed event is marked with a green dot, a day with an event waiting for a decision with a yellow one, and holidays with a star; the last day of data is in brackets. Click a day to see what is on it, or click a later day as well to select a range, and the note form beside the calendar then asks what is happening on those days without making you type the date (the date is added to the note for you). After the daily run above, a note from the last day of data is waiting there, and the label "Mock interpreter" is visible because no API key is set. Confirm the waiting event (the Confirm button is green and Reject red, matching the calendar's dots), then press Refresh forecasts at the top of the page (it asks for confirmation first). In the default demo, two flags clear, the page lists them under "Cleared since the last run" with the event named as the reason, and the affected lots show chips such as "Home game +27%", the model's estimate of how much that event lifts demand.
- **Reports** compares, for each completed week and item, what the system projected would be left of the lots that expired that week (as shown three days before each expired) with what was actually scanned as discarded, and lists items that discarded more than their weekly threshold three weeks running, with the scans behind each. The comparison is at item level only, because a discard scan records no lot.
- **Action log** shows the review and action just recorded, and signing in as `demo-staff` shows the same screens with no controls.

**Seeing a failed daily run.** To see what the manager sees when a day goes wrong, run the daily command against the demo database again in the second terminal. Each of these is safe to run on the demo:

```
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/generated/demo --simulate-failure ingest
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/generated/demo
.venv\Scripts\python.exe -m src.pipeline --db data/demo.db --feeds data/incoming
```

- The first forces the ingest stage to fail, as a test aid that changes no data.
- The second loads the demo's history files again, which are already in the database, so the run stops with "no new sales data", as it would on a day the files never arrive. Running the `next_day` command a second time does the same.
- The third points at a folder that does not exist, so the sales file is missing, a real failure rather than a simulated one.

Each command prints its stages and the result. Then reload the dashboard the same way, by pressing **R** or choosing Rerun from the ⋮ menu (switching tabs is not enough): a red banner above the tabs says the results are not current, which stage failed and why, and how old the results shown are, and the large date reads "Last good data". As the manager, press Refresh forecasts to clear it, since a successful run makes the page current again. Note the `--db data/demo.db`: without it the command uses `data/deli.db`, a different database from the one the demo dashboard shows.

## Running it step by step

The demo setup is a convenience, and the same result can be reached with the individual commands, which also show where each component starts and ends:

```
.venv\Scripts\python.exe -m src.generate_data --items 40 --weeks 26 --seed 42 --out data/generated
.venv\Scripts\python.exe -m src.ingest --feeds data/generated --db data/deli.db
.venv\Scripts\python.exe -m src.interpreter --db data/deli.db --confirm-synthetic
.venv\Scripts\python.exe -m src.risk --db data/deli.db
.venv\Scripts\python.exe -m src.access add-user maria --name "Maria Lopez" --role manager
.venv\Scripts\python.exe -m streamlit run app.py
```

The `--confirm-synthetic` flag confirms every event proposed from the generated notes as "synthetic backfill", which exists only so that generated history gives the model past events to learn from; on a live deployment every event goes through a manager. The `add-user` command asks for a password of at least eight characters. The dashboard reads the database named by the `DELI_DB` environment variable and falls back to `data/deli.db`. If the schema has changed since a database was made, delete the file and load again, since the schema does not migrate.

## The daily command

In use, one command runs the whole day: it loads the day's files, reads any new notes, forecasts and runs the risk engine, and updates the weekly calibration, logging each stage with its status and time. In a real deployment the deli's files would be copied into a folder every day, `data/incoming` in the example below; that folder is not part of the repository, so for a try on generated data use the demo commands above instead.

```
.venv\Scripts\python.exe -m src.pipeline --feeds data/incoming --db data/deli.db
```

A missing or rejected sales file, or a day with no new sales, stops the run, since the data date cannot move forward. A failed forecast writes nothing, so the last good results stay. A failed note interpretation does not stop the forecast, and a failed weekly calibration leaves the day's flags current. Whenever the latest run failed or found no new data, the dashboard shows a red banner above the tabs naming the stage, the reason, and the run whose results are shown with how old they are, and the large date changes to "Last good data". The next successful run, or a manager's Refresh, removes it ("Seeing a failed daily run" in the demo section shows this step by step). The prototype does not install a scheduler: run the command once a day after the files arrive, with Windows Task Scheduler (a daily task running the command above from the repository folder) or with cron elsewhere.

A daily run over 500 generated items took 57 seconds on my laptop (3 seconds to load the files, 53 to forecast and run the risk engine including the weekly backtest), against the report's limit of 30 minutes. To measure it yourself: `.venv\Scripts\python.exe -m scripts.time_pipeline --items 500`.

## Configuration

Settings live in three small YAML files, each explained line by line in its own comments, so that thresholds and windows can be tuned without touching code. `data/pipeline_config.yaml` holds the pipeline's starting values from the report: the baseline window, the 14-day forecast horizon, the flag threshold, how many missing sales days suppress a flag, the model's training and backtest windows, the event date window, and the language model used to read notes (`interpreter_model`). `data/generator_config.yaml` holds the synthetic-data parameters, such as the weekday pattern, shelf lives, and delivery sizes. `data/access_config.yaml` names the one store and department the dashboard serves, and an account assigned to any other is refused.

To read notes with a real language model instead of the mock, copy `.env.example` to `.env` and put an Anthropic API key in `ANTHROPIC_API_KEY`. The file is ignored by git. Only the text of a note and the current date are ever sent. This path has been run once against the live service (see Testing); `python -m scripts.eval_interpreter --data <folder> --real` repeats that check, at a small cost.

## Testing

```
.venv\Scripts\python.exe -m pytest
```

The suite takes a few minutes, mostly in the tests that train the forecast model on generated data. No test can reach the Anthropic API: a shared fixture removes the key and makes building a real client fail, so the event interpreter is always exercised through the mock or a fake client. Each evidence item in the report (E1 to E14) has a stated pass condition, and the tests below are what show it, with the three that are not met yet marked.

| Evidence | What it checks | Where |
|---|---|---|
| E1, E2 | A two-line delivery becomes two lots; missing sales days become gaps and exceptions, never zeros | `tests/test_ingest.py` |
| E3 | Flags and ranking for the hand-calculated scenarios S1 and S2, and on generated data | `tests/test_risk.py`, `tests/test_risk_end_to_end.py` |
| E4 | The model's error is reported beside the baseline's, and the baseline is used when the model loses | `tests/test_backtest.py` and related |
| E5, E6 | An unconfirmed event changes nothing; interpreter scoring (the mock in the tests; the real model once, 100% on 36 generated notes, see Limitations) | `tests/test_events_e5.py`, `tests/test_eval_interpreter.py` |
| E7 | Review, dismissal, and action are logged and nothing is executed | `tests/test_review.py` |
| E10 | Unauthenticated and unassigned users are denied; no employee ID appears in any output | `tests/test_access.py`, `tests/test_dashboard_privacy.py` |
| E12, E13, E14 | 25 flags in one list; each flag traces to its lot, forecast, context, and allocation; every projected number carries its label | `tests/test_app.py`, `tests/test_views.py` |
| E8 | The weekly report shows projected against discarded per item, and a three-week pattern with its scans, with no lot-level claim | `tests/test_calibration.py`, `tests/test_demo_setup.py` |
| E9 | A forced stage failure shows the stale banner with the age of the last good run | `tests/test_pipeline.py` |
| E11 | A daily run over 500 items finishes within 30 minutes | `scripts/time_pipeline.py` (57 seconds; not part of the test suite) |

Three scripts report on the forecast and the interpreter and are not part of the test suite: `python -m scripts.check_effects --data data/generated` prints how well the generated weekday, holiday, and event effects are recovered, `python -m scripts.check_event_benefit` shows how much confirmed events improve the forecast and how early they must be known, and `python -m scripts.eval_interpreter --data data/generated` scores an interpreter on the generated notes (add `--real` to use the API, which costs a small amount and is never run by the tests).

## Sample data and privacy

The generator writes four feeds (`items.csv`, `receiving.csv`, `sales.csv`, `discards.csv`) plus `notes.csv`, and a `truth/` folder that records what was injected so that tests can check the answers. The pipeline never reads `truth/`. The discard feed carries an employee ID, as real scan logs do, and ingestion drops it before anything is stored, so it appears in no table, view, or log; a test checks this against generated data. The format of each file and the injected effects are documented in `docs/synthetic-data-spec.md`. Please do not add real store data, credentials, or a `.env` file to the repository.

## Known limitations

These are the limits I know about, and I would rather state them than leave a reader to find them.

- **The forecast learns an effect only from enough examples.** Roughly 20 item-days in the history must have seen a holiday or event for the model to learn it, so a holiday it has never seen (Thanksgiving, in a 26-week dataset) is forecast like an ordinary day, and the dashboard says "no effect learned" instead of showing zero.
- **Events help only once they are confirmed.** A note is usually written a day or two before an event, so a forecast made earlier, or an order already placed, does not include it. In the prototype's tests, confirmed events changed nothing for forecasts made on a Monday for the following two weeks, and reduced error by about 9% once each was known the day before.
- **Interpreter accuracy is measured only on notes I generated.** The mock follows the generator's wording, so its perfect score shows that the pipeline works and says nothing about how well a language model reads a real manager's notes. On 2026-12-05 the real interpreter (`claude-opus-5-5`) read all 36 generated notes: 100% schema-valid on the first attempt, 100% event-type accuracy (21 real events and 15 non-events or ambiguous notes), and every event's day inside its dates. Those notes come from a handful of templates, so this shows the request and the answers work; it does not show how well the model reads a real manager's messier notes.
- **Per-lot stock is an estimate.** Sales are recorded per item, not per lot, so the allocation assumes the oldest lot sells first, which depends on how the deli actually rotates. A lost sales row or delivery leaves the estimate wrong for that item afterwards.
- **The projected range is approximate.** Each day's 10th and 90th percentile is used on its own, so the range on a flag is not an exact 80% interval for the lot's total.
- **Records cannot be corrected in the prototype.** A lot with no expiration date stays in the exception queue until the data is fixed at the source, and a manager can only mark the exception resolved, with a note.
- **Sign-in is basic.** Accounts are made at the command line, passwords are stored as salted hashes, and there is no lockout, password reset, or single sign-on. The dashboard serves one store and department.
- **Scope.** There is no ordering, point-of-sale, or pricing integration, no weather feed (severe weather enters as a manager-confirmed event), and no real-time processing.

## AI assistance

Most of the code in this repository was drafted with Claude Code and then run, tested, and reviewed before it was kept, and I made the design decisions along the way. Each material use is recorded in `docs/AI_ASSISTANCE.md`, including what was proposed, what I decided, what was rejected or revised, and the validation that was actually run. Within the product itself, the one language-model component only proposes events from a manager's notes, and nothing it says reaches a forecast until the manager confirms it.

## Repository layout

```
app.py              the Streamlit dashboard (a thin page; the rules live in src/)
src/                ingestion, stock estimate, forecasts, risk engine, interpreter, access, review, views
scripts/            demo setup, and the evaluation scripts described above
tests/              the test suite
data/               the three config files; generated data and databases are ignored by git
docs/               the Solution Design Report, design drafts for each step, the AI log, report changes
```

## Documentation

`docs/CEN4010 - Assignment 2 - Solution Design Report Draft.md` is the reading copy of the report, with the requirements, architecture, and evidence items used above. The design draft for each build step (`docs/step2-...` to `docs/step6-...`) records the options considered and the decisions made. `docs/AI_ASSISTANCE.md` is the AI log, and `docs/report-changes.md` tracks each change the report needed as the prototype was built.

## License and contributing

The project is released under the MIT License (see `LICENSE`). `CONTRIBUTING.md` explains how to run the tests and what changes are in scope; in short, the system flags lots at risk and leaves every decision to the manager, so changes that order, mark down, rotate, or discard stock are out of scope.
