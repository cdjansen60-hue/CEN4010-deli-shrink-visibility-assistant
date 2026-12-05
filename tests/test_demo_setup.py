"""The demo build: one command that leaves a database a person can sign in to and look at."""
import datetime as dt
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from scripts import demo_setup
from scripts.demo_setup import DEMO_PASSWORD, DemoError, build_demo, describe, prepare_db
from src.access import AccessConfig, AccessDenied, authenticate
from src.db import connect

ACCESS = AccessConfig("store-001", "deli")
APP = str(Path(__file__).resolve().parent.parent / "app.py")
SMALL = dict(n_items=12, weeks=26, seed=42)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo")
    db = folder / "demo.db"
    summary = build_demo(db, folder / "feeds", log=lambda message: None, **SMALL)
    return db, summary


def rows(db, sql, args=()):
    connection = connect(db)
    try:
        return connection.execute(sql, args).fetchall()
    finally:
        connection.close()


# ------------------------------------------------------------------ what the build leaves
def test_the_summary_describes_a_populated_demo(built):
    db, summary = built
    assert summary["lots"] > 10 and summary["flags"] > 0 and summary["run_id"] == 2
    assert summary["as_of"] == dt.date(2026, 11, 16) and summary["db"] == db
    assert summary["events_confirmed"] >= 10 and summary["events_waiting"] == 1


def test_the_engine_ran_twice_the_day_apart_so_there_is_a_previous_run(built):
    db, summary = built
    runs = rows(db, "SELECT id, as_of FROM run ORDER BY id")
    assert runs == [(1, "2026-11-15"), (2, "2026-11-16")]
    assert rows(db, "SELECT COUNT(*) FROM lot_projection WHERE run_id = 1")[0][0] > 0


def test_the_manager_and_staff_accounts_sign_in_with_the_demo_password(built):
    db, _ = built
    connection = connect(db)
    try:
        manager = authenticate(connection, ACCESS, "demo-manager", DEMO_PASSWORD)
        staff = authenticate(connection, ACCESS, "demo-staff", DEMO_PASSWORD)
        assert (manager.role, staff.role) == ("manager", "staff")
        with pytest.raises(AccessDenied):
            authenticate(connection, ACCESS, "demo-manager", "not the password")
    finally:
        connection.close()
    assert len(rows(db, "SELECT username FROM app_user")) == 2


def test_past_events_are_confirmed_as_backfill_and_the_as_of_days_note_waits_for_a_person(built):
    db, _ = built
    waiting = rows(db, "SELECT note.note_id, note.note_date, note.note_text, event_candidate.status, "
                       "event_candidate.decided_by FROM event_candidate JOIN note USING (note_id) "
                       "WHERE event_candidate.status = 'proposed'")
    assert [(w[1], w[3], w[4]) for w in waiting] == [("2026-11-16", "proposed", None)]
    assert "playoff" in waiting[0][2]
    decided = rows(db, "SELECT DISTINCT decided_by FROM event_candidate WHERE status != 'proposed'")
    assert decided == [("synthetic backfill",)]
    assert rows(db, "SELECT COUNT(*) FROM event_candidate WHERE status NOT IN ('proposed', 'confirmed')")[0][0] == 0


def test_every_note_was_read_by_the_mock_interpreter_even_with_an_api_key_set(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")      # conftest makes a real client fail
    db = tmp_path / "demo.db"
    build_demo(db, tmp_path / "feeds", log=lambda message: None, **SMALL)
    assert rows(db, "SELECT DISTINCT interpreter_version FROM note WHERE interpreter_version IS NOT NULL") == [
        ("mock-rules-1",)]


def test_a_single_run_can_be_asked_for(tmp_path):
    db = tmp_path / "demo.db"
    build_demo(db, tmp_path / "feeds", previous_run=False, log=lambda message: None, **SMALL)
    assert rows(db, "SELECT COUNT(*) FROM run")[0][0] == 1


def test_the_instructions_name_the_accounts_and_how_to_start_the_page(built):
    text = describe(built[1])
    assert "demo-manager / demo-password" in text and "demo-staff / demo-password" in text
    assert "DELI_DB" in text and "streamlit run app.py" in text and "--launch" in text
    assert "1 event note is waiting" in text and "synthetic backfill" in text


# ------------------------------------------------------------------ rebuilding and safety
def test_building_again_starts_clean_and_does_not_duplicate_anything(tmp_path):
    db = tmp_path / "demo.db"
    for _ in range(2):
        build_demo(db, tmp_path / "feeds", log=lambda message: None, **SMALL)
    assert rows(db, "SELECT COUNT(*) FROM run")[0][0] == 2
    assert rows(db, "SELECT COUNT(*) FROM app_user")[0][0] == 2


def test_a_database_that_is_not_a_demo_is_never_replaced_without_force(tmp_path):
    real = tmp_path / "deli.db"
    real.write_bytes(b"my real work")
    with pytest.raises(DemoError, match="not a demo database"):
        build_demo(real, tmp_path / "feeds", log=lambda message: None, **SMALL)
    assert real.read_bytes() == b"my real work"
    with pytest.raises(DemoError):
        prepare_db(real)
    prepare_db(real, force=True)
    assert not real.exists()


def test_leftover_journal_files_are_cleared_with_the_old_demo_database(tmp_path):
    db = tmp_path / "demo.db"
    db.write_bytes(b"old")
    for suffix in ("-wal", "-shm", "-journal"):
        Path(str(db) + suffix).write_bytes(b"x")
    prepare_db(db)
    assert not [p for p in tmp_path.iterdir()]


def test_the_default_paths_are_the_demo_files_and_are_ignored_by_git():
    root = Path(demo_setup.__file__).resolve().parent.parent
    assert demo_setup.DEMO_DB == root / "data" / "demo.db" and "demo" in demo_setup.DEMO_DB.name
    assert demo_setup.DEMO_FEEDS == root / "data" / "generated" / "demo"
    ignored = (root / ".gitignore").read_text()
    assert "*.db" in ignored and "data/generated/" in ignored


# ------------------------------------------------------------------ the page on the demo
def test_the_page_opens_on_the_demo_with_changes_and_an_event_waiting(built, monkeypatch):
    db, _ = built
    monkeypatch.setenv("DELI_DB", str(db))
    connection = connect(db)
    page = AppTest.from_file(APP, default_timeout=120)
    page.session_state["user"] = authenticate(connection, ACCESS, "demo-manager", DEMO_PASSWORD)
    connection.close()
    page.run()
    assert not page.exception
    overview = next(e.value for e in page.dataframe if "Will sell (projected)" in e.value.columns)
    assert len(overview) > 10 and (overview["Change"] != "").any()      # compared with the day before
    text = "\n".join(m.value for m in page.markdown)
    assert "Compared with run 1" in text
    assert any(b.label == "Confirm" for b in page.button)                # the waiting event
    assert any(w.value.startswith("Mock interpreter") for w in page.warning)


def test_the_waiting_event_can_be_confirmed_and_refreshed_on_the_demo(tmp_path, monkeypatch):
    db = tmp_path / "demo.db"
    build_demo(db, tmp_path / "feeds", log=lambda message: None, **SMALL)
    monkeypatch.setenv("DELI_DB", str(db))
    connection = connect(db)
    page = AppTest.from_file(APP, default_timeout=120)
    page.session_state["user"] = authenticate(connection, ACCESS, "demo-manager", DEMO_PASSWORD)
    connection.close()
    page.run()
    next(b for b in page.button if b.label == "Confirm").click()
    page.run()
    assert rows(db, "SELECT status, decided_by FROM event_candidate WHERE decided_by = 'demo-manager'") == [
        ("confirmed", "demo-manager")]
    next(b for b in page.button if b.label == "Refresh forecasts").click()
    page.run()
    next(b for b in page.button if b.label == "Refresh now").click()
    page.run()
    assert rows(db, "SELECT COUNT(*) FROM run")[0][0] == 3
    assert any(s.value.startswith("Refreshed: run 3") for s in page.success)


# ------------------------------------------------------------------ the command
def test_launch_starts_streamlit_on_the_demo_database(tmp_path, monkeypatch):
    db = tmp_path / "demo.db"
    calls = []
    monkeypatch.setattr(demo_setup.subprocess, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(demo_setup, "DEMO_FEEDS", tmp_path / "feeds")
    monkeypatch.setattr(sys, "argv", ["demo_setup", "--db", str(db), "--items", "12", "--launch"])
    demo_setup.main()
    (args, kwargs), = calls
    assert args[0][1:4] == ["-m", "streamlit", "run"] and args[0][4].endswith("app.py")
    assert kwargs["env"]["DELI_DB"] == str(db)


def test_without_launch_nothing_is_started(tmp_path, monkeypatch, capsys):
    db = tmp_path / "demo.db"
    calls = []
    monkeypatch.setattr(demo_setup.subprocess, "run", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(demo_setup, "DEMO_FEEDS", tmp_path / "feeds")
    monkeypatch.setattr(sys, "argv", ["demo_setup", "--db", str(db), "--items", "12"])
    demo_setup.main()
    assert calls == [] and "Demo ready" in capsys.readouterr().out


def test_a_refused_rebuild_exits_with_a_message_and_starts_nothing(tmp_path, monkeypatch):
    real = tmp_path / "deli.db"
    real.write_bytes(b"x")
    monkeypatch.setattr(sys, "argv", ["demo_setup", "--db", str(real), "--launch"])
    with pytest.raises(SystemExit, match="not a demo database"):
        demo_setup.main()
    assert real.exists()
