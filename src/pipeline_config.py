"""Pipeline settings, read from data/pipeline_config.yaml (each setting is explained there).

The file is checked on load so a typo or an impossible value stops the run instead of
quietly changing the flags.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "pipeline_config.yaml"


@dataclass(frozen=True)
class PipelineConfig:
    baseline_weeks: int
    min_history_weeks: int
    horizon_cap_days: int
    flag_min_units: float
    flag_fraction: float
    gap_suppress_days: int
    min_training_weeks: int
    level_weeks: int
    backtest_weeks: int
    model_max_iterations: int
    random_seed: int
    event_window_back_days: int
    event_window_ahead_days: int
    rationale_max_chars: int
    interpreter_model: str
    calibration_lead_days: int
    pattern_weeks: int
    pattern_fraction: float

    def __post_init__(self):
        for name in ("baseline_weeks", "min_history_weeks", "horizon_cap_days",
                     "gap_suppress_days", "min_training_weeks", "level_weeks",
                     "backtest_weeks", "model_max_iterations", "event_window_ahead_days",
                     "rationale_max_chars", "calibration_lead_days", "pattern_weeks"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a whole number of at least 1, got {value!r}")
        if (isinstance(self.pattern_fraction, bool)
                or not isinstance(self.pattern_fraction, (int, float))
                or not 0 <= self.pattern_fraction < 1):
            raise ValueError(f"pattern_fraction must be from 0 up to (not including) 1, "
                             f"got {self.pattern_fraction!r}")
        if not isinstance(self.interpreter_model, str) or not self.interpreter_model.strip():
            raise ValueError(f"interpreter_model must be a model name, got {self.interpreter_model!r}")
        if (isinstance(self.event_window_back_days, bool)
                or not isinstance(self.event_window_back_days, int)
                or self.event_window_back_days < 0):
            raise ValueError("event_window_back_days must be a whole number from 0, got "
                             f"{self.event_window_back_days!r}")
        if (isinstance(self.random_seed, bool) or not isinstance(self.random_seed, int)
                or self.random_seed < 0):
            raise ValueError(f"random_seed must be a whole number from 0, got {self.random_seed!r}")
        if isinstance(self.flag_min_units, bool) or not isinstance(self.flag_min_units, (int, float)) \
                or self.flag_min_units <= 0:
            raise ValueError(f"flag_min_units must be above 0, got {self.flag_min_units!r}")
        if isinstance(self.flag_fraction, bool) or not isinstance(self.flag_fraction, (int, float)) \
                or not 0 <= self.flag_fraction < 1:
            raise ValueError(f"flag_fraction must be from 0 up to (not including) 1, "
                             f"got {self.flag_fraction!r}")


def load_config(path=DEFAULT_PATH) -> PipelineConfig:
    with open(path, encoding="utf-8") as config_file:
        raw = yaml.safe_load(config_file)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must hold a list of settings")
    known = {field.name for field in fields(PipelineConfig)}
    unknown = sorted(set(raw) - known)
    missing = sorted(known - set(raw))
    if unknown:
        raise ValueError(f"unknown setting(s) in {path}: {', '.join(unknown)}")
    if missing:
        raise ValueError(f"missing setting(s) in {path}: {', '.join(missing)}")
    return PipelineConfig(**raw)
