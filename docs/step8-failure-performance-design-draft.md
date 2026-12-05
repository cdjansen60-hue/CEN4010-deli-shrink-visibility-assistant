# Step 8 Design Draft: Failure Handling and Performance

Draft for Caleb's review, written 2026-12-05 from the design report (NFR-1, NFR-7, E9, E11, K6, the `run_log` entity in 7.3, the control logic and error table in 7.3), CLAUDE.md, and the code as of commit `8307f08`. Caleb accepted D1 to D7 as recommended on 2026-12-05, and step 8 is built (see Section 4 for the measured E11 result).

## 1. What step 8 delivers

Done when **E9** and **E11** pass (report 8.1):

- **E9.** "A forced stage failure shows the stale banner with the age of the last good run." (NFR-7: when a daily run fails, show the last successful results with a banner stating their age, and never present stale results as current.)
- **E11.** "A daily run over 500 synthetic items finishes within 30 minutes." (NFR-1.)

Also in scope: the single daily pipeline command the report's control logic describes, which today takes three commands (`src.ingest`, `src.interpreter`, `src.risk`), and the run log (K6, the report's `run_log` entity) that both the banner and the timing need.

Not in scope: a scheduler. The prototype gives the command and says how to schedule it (Windows Task Scheduler or cron); it does not install one.

## 2. Proposed design

**One daily command.** `python -m src.pipeline --feeds data/incoming --db data/deli.db` runs the report's stages in order:

| Stage | What it does | If it fails |
|---|---|---|
| ingest | `load_all` on the day's files | Later stages do not run (D2) |
| interpret | read pending notes (Claude with a key, else the mock) | Logged; later stages still run, since only confirmed events reach the forecast and a note left pending is retried next time |
| forecast and risk | `run_risk`, which already falls back to the baseline if the model fails | Logged; nothing is written, the last good results stay |
| calibrate | the weekly calibration (step 7), already called at the end of `run_risk` | Logged separately (D4) |

**The run log.** A new `pipeline_run` table (id, started_at, finished_at, as_of, status `ok` / `failed` / `no_new_data`, failed_stage, reason, run_id of the results it produced) and `pipeline_stage` (pipeline_run_id, stage, status `ok` / `failed` / `not_run`, started_at, finished_at, a short detail such as record counts). This is the report's `run_log` (run, stage statuses, times, model version via the linked run, record counts). The dashboard's Refresh button writes a pipeline run too, with only the forecast-and-risk and calibrate stages.

**When the page is stale (D1).** The page shows stale results when the most recent pipeline run did not produce new results: it failed, or it found no new data. Then a banner, in the fixed slot above the tabs so the open tab is kept (step 6's lesson), reads for example: "These results are not current. The latest daily run (2026-11-17 06:02) failed at forecast and risk: ModelFailure. Showing run 30, data as of 2026-11-16, finished 26 hours ago." The large data date then says "Last good data: …" instead of "Data as of …", so stale results are never presented as current. A successful run removes the banner.

**Age (D3).** The banner gives both: how old the last good results are in real time (hours or days since that run finished) and the data date they are for. The data date is what the manager orders against; the real time shows the system is behind.

**Forcing a failure for E9 (D5).** Tests force each stage to fail by replacing it. For a person to see the banner, the command takes `--simulate-failure STAGE`, which makes that stage raise and records it as a failure like any other. It is labeled as a test aid in the help text and in the reason recorded ("simulated failure"), and changes no data.

**E11 timing (D6).** `scripts/time_pipeline.py --items 500` generates a 500-item store and times each stage of one daily pipeline run, including the weekly backtest (the slowest case), and prints the result against the 30-minute limit. It is not part of `pytest` (it takes minutes). The measured result goes in the README and the AI log. A first measurement for this draft is in Section 4.

**Scheduling (D7).** The README shows how to run the command once a day after the files arrive, with Task Scheduler on Windows and cron elsewhere, and the prototype stops there.

## 3. Decisions for you

**D1. What makes the page stale?** NFR-7 says "when a daily run fails"; the error table also says to show the banner when a file is missing "if no valid data arrived".
- **Recommendation:** stale when the most recent pipeline run failed or found no new sales data, until a run succeeds. The alternative, stale only on a failure, would show yesterday's results as current on a day the files never came.

**D2. Does a failed ingest stop the forecast?**
- **Recommendation:** yes when the sales file is missing or rejected, since the as-of date cannot move forward without it (the run would repeat yesterday's). A rejected row or a missing optional notes file is not a failure: ingestion already sends those to the exception queue and the run continues, as now.

**D3. Age as real time, data date, or both?**
- **Recommendation:** both, as above.

**D4. Does a failed calibration make the page stale?** Calibration runs after the flags are written.
- **Recommendation:** no. The flags are current; the banner says the weekly report could not be updated, and the Reports tab notes its last calibrated week. The alternative treats any stage failure as a failed run, which would hide good flags behind a stale banner.

**D5. A simulated-failure option for demonstrating E9?**
- **Recommendation:** yes, `--simulate-failure STAGE` on the command line only (never on the page), clearly labeled. Without it, a grader can only see the banner by breaking a file by hand.

**D6. How is E11 shown?**
- **Recommendation:** the timing script, run once and recorded, plus a test that the pipeline records each stage's time (so the run log can show NFR-1 in operation). A 500-item test inside `pytest` would add minutes to every run of the suite.

**D7. Scheduling.** Recommendation: instructions only, as above.

## 4. Measured so far

Measured on 2026-12-05 on this laptop, with the current code run stage by stage rather than through the planned command: 500 generated items, 26 weeks, seed 42, mock interpreter, synthetic events confirmed. Generate 1.9 s; ingest 3.2 s; interpret 0.4 s; forecast and risk with the weekly backtest redone 67.1 s (116 flags, model forecast); the same run with the backtest reused 31.9 s. So a daily run over 500 items takes about 1 to 1.5 minutes, far inside NFR-1's 30 minutes. Measured again through the finished command with `scripts/time_pipeline.py --items 500`: ingest 3.0 s, interpret 0.4 s, forecast and risk 53.3 s (133 flags, model forecast, weekly backtest included), calibration 0.0 s; 56.6 s in all, inside the 30-minute limit.

Found while building: a forced failure is easiest to show on the demo at the ingest stage, because the demo's files are already loaded and a run against them stops at "no new sales data" before reaching forecast and risk. Both make the page stale, as D1 intends.

## 5. Test plan

- **Pipeline:** the stages run in order and each is logged with its status, times and counts; a missing or rejected sales file stops the later stages and marks the run failed; a rejected row does not; an interpreter failure is logged and the forecast still runs; a forecast-and-risk failure writes no run and keeps the last good one; a calibration failure is logged and the run is still ok; a second run with no new sales is `no_new_data`.
- **Stale state (E9):** for each stage, a forced failure gives the banner with the failed stage, the reason, the last good run, its data date and its age; the large date reads "Last good data"; a following successful run clears it; no new data gives the banner; a Refresh failure is logged the same way.
- **Page:** the banner sits in the fixed slot above the tabs (the tabs' position is unchanged, as tested in step 6); staff see it too; with no failures there is no banner.
- **Simulated failure:** `--simulate-failure` makes that stage fail, records "simulated failure", and changes no data.
- **Timing (E11):** the stage times are recorded; the timing script runs on a small store in a test to show it works.
- **Mutation check, as before.**

## 6. New files and changes

New: `src/pipeline.py`, `scripts/time_pipeline.py`, `tests/test_pipeline.py`. Changed: `src/db.py` (two tables), `src/review.py` (Refresh logs a pipeline run), `src/views.py` and `app.py` (the banner and the "Last good data" heading), `scripts/demo_setup.py` (the demo's runs go through the pipeline so its log is filled in), README (the command, scheduling, the timing), CLAUDE.md and the AI log. Report changes are likely for D1 (stale when no new data arrives, which the error table implies but NFR-7 does not say) and D4.
