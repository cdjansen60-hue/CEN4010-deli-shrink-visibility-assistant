"""The daily pipeline and its run log (K6, E9, E11): stages in order, what stops what, and the
record of every run and stage."""
import shutil
import sys

import pytest

from src import pipeline
from src.db import connect
from src.generate_data import generate
from src.interpreter import MockInterpreter
from src.pipeline import (CALIBRATE, FORECAST_RISK, INGEST, INTERPRET, SIMULATED, STAGES,
                          run_pipeline)
import datetime as dt
from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.access import authenticate
from src.views import age_words, page_state
from tests.dashboard_data import ACCESS, PASSWORD, build_store
from tests.risk_data import CONFIG, day


@pytest.fixture(scope="module")
def feeds(tmp_path_factory):
    folder = tmp_path_factory.mktemp("feeds") / "day1"
    generate(folder, n_items=12, weeks=26, seed=42)
    return folder


@pytest.fixture
def db(tmp_path):
    connection = connect(tmp_path / "deli.db")
    yield connection
    connection.close()


def stages(connection, pipeline_run_id):
    return {stage: (status, detail) for stage, status, detail in connection.execute(
        "SELECT stage, status, detail FROM pipeline_stage WHERE pipeline_run_id = ?", (pipeline_run_id,))}


def run_row(connection, pipeline_run_id):
    return connection.execute("SELECT origin, status, failed_stage, reason, as_of, run_id, finished_at "
                              "FROM pipeline_run WHERE id = ?", (pipeline_run_id,)).fetchone()


def count(connection, table):
    return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ------------------------------------------------------------------ a whole daily run
def test_a_daily_run_ingests_interprets_forecasts_and_calibrates_in_order(db, feeds):
    result = run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter())
    assert (result.status, result.failed_stage, result.reason) == ("ok", None, "")
    assert list(result.stages) == [INGEST, INTERPRET, FORECAST_RISK, CALIBRATE]
    logged = stages(db, result.pipeline_run_id)
    assert {stage: status for stage, (status, _) in logged.items()} == dict.fromkeys(STAGES, "ok")
    assert "rows loaded; sales through 2026-11-15" in logged[INGEST][1]
    assert logged[FORECAST_RISK][1].startswith(f"run {result.run.run_id}, as of 2026-11-16")
    origin, status, failed, reason, as_of, run_id, finished = run_row(db, result.pipeline_run_id)
    assert (origin, status, failed, as_of, run_id) == ("daily", "ok", None, "2026-11-16", result.run.run_id)
    assert finished is not None
    assert count(db, "note") > 0 and db.execute("SELECT COUNT(*) FROM note WHERE status = 'pending'").fetchone()[0] == 0


def test_every_stage_records_its_time(db, feeds):
    result = run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter())
    for started, finished, seconds in db.execute(
            "SELECT started_at, finished_at, seconds FROM pipeline_stage WHERE pipeline_run_id = ?",
            (result.pipeline_run_id,)):
        assert started and finished and seconds is not None and seconds >= 0


def test_the_same_files_again_are_no_new_data_and_stop_the_run(db, feeds):
    run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter())
    runs_before = count(db, "run")
    again = run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter())
    assert (again.status, again.failed_stage) == ("no_new_data", None)
    assert again.reason == "no new sales data arrived"
    assert stages(db, again.pipeline_run_id)[INGEST] == ("ok", "no new sales data")
    assert {s for s, (status, _) in stages(db, again.pipeline_run_id).items() if status == "not_run"} == {
        INTERPRET, FORECAST_RISK, CALIBRATE}
    assert count(db, "run") == runs_before


def test_a_missing_sales_file_fails_the_run_at_ingest(db, feeds, tmp_path):
    partial = tmp_path / "partial"
    shutil.copytree(feeds, partial)
    (partial / "sales.csv").unlink()
    result = run_pipeline(db, CONFIG, feeds_dir=partial, interpreter=MockInterpreter())
    assert (result.status, result.failed_stage) == ("failed", INGEST)
    assert result.reason == f"the sales file was rejected: file not found (looked in {partial})"
    assert stages(db, result.pipeline_run_id)[FORECAST_RISK][0] == "not_run" and count(db, "run") == 0


def test_a_folder_that_does_not_exist_is_named_in_the_reason(db, tmp_path):
    result = run_pipeline(db, CONFIG, feeds_dir=tmp_path / "incoming", interpreter=MockInterpreter())
    assert (result.status, result.failed_stage) == ("failed", INGEST)
    assert result.reason.endswith(f"(looked in {tmp_path / 'incoming'})")


def test_a_missing_notes_file_is_not_a_failure(db, feeds, tmp_path):
    partial = tmp_path / "no_notes"
    shutil.copytree(feeds, partial)
    (partial / "notes.csv").unlink()
    assert run_pipeline(db, CONFIG, feeds_dir=partial, interpreter=MockInterpreter()).status == "ok"


# ------------------------------------------------------------------ what stops what (D2, D4)
class BrokenInterpreter(MockInterpreter):
    def interpret(self, note_text, today):
        raise RuntimeError("interpreter crashed")


def test_an_interpreter_failure_is_logged_and_the_forecast_still_runs(db, feeds):
    result = run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=BrokenInterpreter())
    assert result.status == "ok" and result.failed_stage is None and result.run is not None
    assert stages(db, result.pipeline_run_id)[INTERPRET] == ("failed", "RuntimeError: interpreter crashed")
    assert stages(db, result.pipeline_run_id)[FORECAST_RISK][0] == "ok"


@pytest.fixture
def store(tmp_path):
    connection = build_store(tmp_path)
    run_pipeline(connection, CONFIG, as_of=day(55))
    return connection


@pytest.mark.parametrize("stage, status, later_not_run", [
    (FORECAST_RISK, "failed", {CALIBRATE}),
    (CALIBRATE, "ok", set()),                      # the flags were written: the run is still ok
])
def test_a_simulated_failure_is_recorded_and_stops_what_depends_on_it(store, stage, status, later_not_run):
    runs_before = count(store, "run")
    result = run_pipeline(store, CONFIG, as_of=day(56), simulate=stage)
    assert (result.status, result.failed_stage, result.reason) == (status, stage, SIMULATED)
    logged = stages(store, result.pipeline_run_id)
    assert logged[stage] == ("failed", SIMULATED)
    assert {s for s, (st, _) in logged.items() if st == "not_run"} == later_not_run
    assert count(store, "run") == runs_before + (0 if stage == FORECAST_RISK else 1)


def test_a_simulated_ingest_failure_loads_nothing(db, feeds):
    result = run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter(), simulate=INGEST)
    assert (result.status, result.failed_stage, result.reason) == ("failed", INGEST, SIMULATED)
    assert count(db, "sales_daily") == 0 and count(db, "run") == 0


def test_a_failing_forecast_writes_nothing_and_keeps_the_last_good_run(store, monkeypatch):
    last = store.execute("SELECT MAX(id) FROM run").fetchone()[0]

    def broken(connection, config, as_of=None):
        raise ValueError("bad numbers")
    monkeypatch.setattr(pipeline, "run_risk", broken)
    result = run_pipeline(store, CONFIG, as_of=day(56))
    assert (result.status, result.failed_stage, result.reason) == ("failed", FORECAST_RISK, "ValueError: bad numbers")
    assert store.execute("SELECT MAX(id) FROM run").fetchone()[0] == last
    assert run_row(store, result.pipeline_run_id)[4:6] == (None, None)


def test_a_failing_stage_leaves_none_of_its_unfinished_writes(store, monkeypatch):
    def half_done(connection, config, as_of=None):
        connection.execute("INSERT INTO run (as_of, started_at, forecast_source) VALUES ('x', 'x', 'model')")
        raise RuntimeError("crashed halfway")
    runs_before = count(store, "run")
    monkeypatch.setattr(pipeline, "run_risk", half_done)
    assert run_pipeline(store, CONFIG, as_of=day(56)).status == "failed"
    assert count(store, "run") == runs_before


def test_the_stale_banner_names_the_newest_good_run(store):
    run_pipeline(store, CONFIG, as_of=day(56))
    newest = store.execute("SELECT MAX(id) FROM run").fetchone()[0]
    run_pipeline(store, CONFIG, as_of=day(57), simulate=FORECAST_RISK)
    assert page_state(store).last_run_id == newest and newest > 1


def test_a_failing_calibration_leaves_the_flags_written(store, monkeypatch):
    def broken(connection, as_of, config):
        raise RuntimeError("calibration broke")
    monkeypatch.setattr(pipeline, "calibrate", broken)
    result = run_pipeline(store, CONFIG, as_of=day(56))
    assert (result.status, result.failed_stage) == ("ok", CALIBRATE)
    assert result.run is not None and run_row(store, result.pipeline_run_id)[5] == result.run.run_id


def test_an_unknown_stage_to_simulate_is_refused(store):
    with pytest.raises(ValueError, match="must be one of"):
        run_pipeline(store, CONFIG, simulate="weather")


def test_a_run_without_feeds_or_an_interpreter_skips_those_stages(store):
    result = run_pipeline(store, CONFIG, as_of=day(56), origin="refresh")
    assert list(result.stages) == [FORECAST_RISK, CALIBRATE]
    assert run_row(store, result.pipeline_run_id)[0] == "refresh"


# ------------------------------------------------------------------ the command
def test_the_command_prints_each_stage_and_exits_non_zero_on_failure(tmp_path, feeds, monkeypatch, capsys):
    db = tmp_path / "cmd.db"
    monkeypatch.setattr(sys, "argv", ["pipeline", "--feeds", str(feeds), "--db", str(db)])
    with pytest.raises(SystemExit) as ok:
        pipeline.main()
    out = capsys.readouterr().out
    assert ok.value.code == 0 and "forecast and risk" in out and "Pipeline run 1: ok" in out
    order = [out.index(name) for name in ("ingest", "interpret notes", "forecast and risk", "weekly calibration")]
    assert order == sorted(order)                                  # printed in the order they ran
    monkeypatch.setattr(sys, "argv", ["pipeline", "--feeds", str(feeds), "--db", str(db)])
    with pytest.raises(SystemExit) as again:
        pipeline.main()
    assert again.value.code == 1 and "Pipeline run 2: no_new_data (no new sales data arrived)" in capsys.readouterr().out


# ------------------------------------------------------------------ the stale state (NFR-7, E9)
LATER = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)


def test_no_logged_run_or_a_good_one_means_the_page_is_current(store):
    assert page_state(store) is None                       # the fixture's run succeeded
    store.execute("DELETE FROM pipeline_stage"); store.execute("DELETE FROM pipeline_run")
    store.commit()
    assert page_state(store) is None                       # no run logged at all


@pytest.mark.parametrize("stage, words", [
    (FORECAST_RISK, "failed at forecast and risk: simulated failure"),
])
def test_a_failed_run_makes_the_page_stale_and_names_the_last_good_run_and_its_age(store, stage, words):
    good = store.execute("SELECT id, as_of FROM run ORDER BY id DESC LIMIT 1").fetchone()
    run_pipeline(store, CONFIG, as_of=day(56), simulate=stage)
    state = page_state(store)
    assert state.stale and (state.last_run_id, str(state.last_as_of)) == good
    assert state.message.startswith("These results are not current. The latest daily run (")
    assert f"UTC) {words}." in state.message
    assert f"Showing run {good[0]}, data as of {good[1]}, made " in state.message
    later = page_state(store, now=LATER)
    assert later.age.endswith("days") and f"made {later.age} ago." in later.message


def test_an_ingest_failure_with_no_results_yet_says_there_is_nothing_earlier(db, feeds):
    run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter(), simulate=INGEST)
    state = page_state(db)
    assert state.stale and state.last_run_id is None
    assert state.message.endswith("failed at ingest: simulated failure. There are no earlier results to show.")


def test_no_new_data_is_stale_too(db, feeds):
    run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter())
    run_pipeline(db, CONFIG, feeds_dir=feeds, interpreter=MockInterpreter())
    state = page_state(db)
    assert state.stale and "found no new sales data." in state.message


def test_a_successful_run_clears_the_stale_state(store):
    run_pipeline(store, CONFIG, as_of=day(56), simulate=FORECAST_RISK)
    assert page_state(store).stale
    run_pipeline(store, CONFIG, as_of=day(56))
    assert page_state(store) is None


def test_a_failed_calibration_is_a_note_not_a_stale_page(store):
    run_pipeline(store, CONFIG, as_of=day(56), simulate=CALIBRATE)
    state = page_state(store)
    assert not state.stale and state.last_run_id is None
    assert "The flags are current, but the weekly calibration could not be updated" in state.message


def test_a_failed_refresh_is_named_as_a_refresh(store):
    run_pipeline(store, CONFIG, as_of=day(56), simulate=FORECAST_RISK, origin="refresh")
    assert page_state(store).message.startswith("These results are not current. The latest refresh (")


def test_a_run_still_going_does_not_count_as_the_latest(store):
    store.execute("INSERT INTO pipeline_run (origin, started_at, status) VALUES ('daily', 'now', 'running')")
    store.commit()
    assert page_state(store) is None


@pytest.mark.parametrize("seconds, words", [(20, "less than a minute"), (60, "1 minute"), (150, "2 minutes"),
                                            (3600, "1 hour"), (7200 + 59, "2 hours"), (86400 * 3, "3 days")])
def test_ages_read_in_words(seconds, words):
    start = dt.datetime(2026, 11, 16, tzinfo=dt.timezone.utc)
    assert age_words(start.isoformat(), start + dt.timedelta(seconds=seconds)) == words
    assert age_words(start.isoformat(), start - dt.timedelta(seconds=30)) == "less than a minute"


# ------------------------------------------------------------------ the banner on the page (E9)
APP = str(Path(__file__).resolve().parent.parent / "app.py")


def open_page(connection, path, monkeypatch, name="maria"):
    monkeypatch.setenv("DELI_DB", str(path))
    page = AppTest.from_file(APP, default_timeout=60)
    page.session_state["user"] = authenticate(connection, ACCESS, name, PASSWORD)
    return page.run()


def tabs_at(page):
    return next(i for i, child in page.main.children.items() if getattr(child, "type", None) == "tab_container")


@pytest.mark.parametrize("stage", [FORECAST_RISK, CALIBRATE])
def test_a_forced_failure_shows_the_banner_above_the_tabs_without_moving_them(store, tmp_path, monkeypatch, stage):
    normal = open_page(store, tmp_path / "test.db", monkeypatch)
    assert not normal.error and tabs_at(normal) is not None
    run_pipeline(store, CONFIG, as_of=day(56), simulate=stage)
    page = open_page(store, tmp_path / "test.db", monkeypatch)
    big = [m.value for m in page.markdown if "font-size:2.2rem" in m.value][0]
    if stage == FORECAST_RISK:
        assert page.error[0].value.startswith("These results are not current.")
        assert "Last good data: Sun 2026-07-26" in big
    else:
        assert page.warning[0].value.startswith("The flags are current") and not page.error
        assert "Data as of" in big
    assert tabs_at(page) == tabs_at(normal)


def test_staff_see_the_banner_too(store, tmp_path, monkeypatch):
    run_pipeline(store, CONFIG, as_of=day(56), simulate=FORECAST_RISK)
    assert open_page(store, tmp_path / "test.db", monkeypatch, "sam").error[0].value.startswith(
        "These results are not current.")
