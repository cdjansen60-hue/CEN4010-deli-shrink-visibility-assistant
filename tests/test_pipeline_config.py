import pytest

from src.pipeline_config import PipelineConfig, load_config

GOOD = """
baseline_weeks: 4
min_history_weeks: 4
horizon_cap_days: 14
flag_min_units: 1
flag_fraction: 0.10
gap_suppress_days: 2
min_training_weeks: 8
level_weeks: 8
backtest_weeks: 8
model_max_iterations: 100
random_seed: 42
event_window_back_days: 1
event_window_ahead_days: 14
rationale_max_chars: 200
interpreter_model: claude-opus-5-5
calibration_lead_days: 3
pattern_weeks: 3
pattern_fraction: 0.10
"""


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_shipped_file_holds_the_report_starting_values():
    config = load_config()
    assert config == PipelineConfig(baseline_weeks=4, min_history_weeks=4, horizon_cap_days=14,
                                    flag_min_units=1, flag_fraction=0.10, gap_suppress_days=2,
                                    min_training_weeks=8, level_weeks=8, backtest_weeks=8,
                                    model_max_iterations=100, random_seed=42,
                                    event_window_back_days=1, event_window_ahead_days=14, rationale_max_chars=200,
                                    interpreter_model="claude-opus-5-5",
                                    calibration_lead_days=3, pattern_weeks=3, pattern_fraction=0.10)


def test_a_misspelled_setting_stops_the_load(tmp_path):
    path = write(tmp_path, GOOD.replace("flag_fraction", "flag_fracton"))
    with pytest.raises(ValueError, match="unknown setting.*flag_fracton"):
        load_config(path)


def test_a_missing_setting_stops_the_load(tmp_path):
    path = write(tmp_path, GOOD.replace("gap_suppress_days: 2", ""))
    with pytest.raises(ValueError, match="missing setting.*gap_suppress_days"):
        load_config(path)


@pytest.mark.parametrize("old, new", [
    ("horizon_cap_days: 14", "horizon_cap_days: 0"),
    ("baseline_weeks: 4", "baseline_weeks: 2.5"),
    ("flag_min_units: 1", "flag_min_units: 0"),
    ("flag_fraction: 0.10", "flag_fraction: 1"),
    ("flag_fraction: 0.10", "flag_fraction: -0.1"),
    ("gap_suppress_days: 2", "gap_suppress_days: yes"),
    ("model_max_iterations: 100", "model_max_iterations: 0"),
    ("backtest_weeks: 8", "backtest_weeks: 0"),
    ("random_seed: 42", "random_seed: -1"),
    ("random_seed: 42", "random_seed: 4.2"),
    ("event_window_back_days: 1", "event_window_back_days: -1"),
    ("event_window_ahead_days: 14", "event_window_ahead_days: 0"),
    ("rationale_max_chars: 200", "rationale_max_chars: 0"),
    ("interpreter_model: claude-opus-5-5", "interpreter_model: ''"),
    ("interpreter_model: claude-opus-5-5", "interpreter_model: 5"),
    ("calibration_lead_days: 3", "calibration_lead_days: 0"),
    ("pattern_weeks: 3", "pattern_weeks: 0"),
    ("pattern_fraction: 0.10", "pattern_fraction: 1.0"),
    ("pattern_fraction: 0.10", "pattern_fraction: -0.1"),
])
def test_impossible_values_stop_the_load(tmp_path, old, new):
    with pytest.raises(ValueError):
        load_config(write(tmp_path, GOOD.replace(old, new)))
