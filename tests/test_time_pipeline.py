"""The E11 timing script works end to end (on a small store; the 500-item run is done by hand)."""
import sys

from scripts import time_pipeline
from scripts.time_pipeline import LIMIT_SECONDS, report
from src.pipeline import STAGES


def test_a_small_timing_run_logs_every_stage_and_reports_against_the_limit(tmp_path):
    rows, generated, status = time_pipeline.time_pipeline(12, 26, 42, tmp_path)
    assert status == "ok" and generated > 0
    assert [row[0] for row in rows] == list(STAGES) and all(row[1] == "ok" for row in rows)
    assert all(row[2] is not None and row[2] >= 0 for row in rows)
    text = report(rows, generated, status, 12)
    assert "within the 30-minute limit (NFR-1); pipeline status ok." in text and "forecast and risk" in text


def test_the_report_says_when_the_limit_is_missed_or_the_run_failed():
    slow = [("ingest", "ok", LIMIT_SECONDS + 1, "")]
    assert "NOT within the 30-minute limit" in report(slow, 1.0, "ok", 500)
    assert "NOT within" in report([("ingest", "failed", 1.0, "x")], 1.0, "failed", 500)


def test_the_command_prints_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["time_pipeline", "--items", "12", "--out", str(tmp_path)])
    time_pipeline.main()
    assert "Daily run:" in capsys.readouterr().out
