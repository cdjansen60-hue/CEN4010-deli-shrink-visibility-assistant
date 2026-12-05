"""Shared setup for the risk engine tests: a config, small stock builders, and a tiny data
store (eight weeks of steady sales plus one S1-style lot received on the as-of morning)."""
import datetime as dt

from src.baseline import Baseline
from src.db import connect, initialize
from src.pipeline_config import PipelineConfig
from src.risk import flag_item
from src.stock import ItemStock, LotStock

CONFIG = PipelineConfig(baseline_weeks=4, min_history_weeks=4, horizon_cap_days=14,
                        flag_min_units=1, flag_fraction=0.10, gap_suppress_days=2,
                        min_training_weeks=8, level_weeks=8, backtest_weeks=8,
                        model_max_iterations=100, random_seed=42,
                        event_window_back_days=1, event_window_ahead_days=14, rationale_max_chars=200,
                        interpreter_model="claude-opus-5-5",
                        calibration_lead_days=3, pattern_weeks=3, pattern_fraction=0.10)
AS_OF = dt.date(2026, 6, 1)          # a Monday


def day(n):
    return AS_OF + dt.timedelta(days=n)


def lot(line_id, qty, expires_in, received=0, item_id="ITM1"):
    """A lot received `received` days after the as-of date (0 = this morning)."""
    expiration = None if expires_in is None else day(expires_in)
    return LotStock(line_id, item_id, qty, day(received), expiration, qty)


def constant_demand(per_day, **changes):
    return Baseline("ITM1", "ok", expected_by_weekday={weekday: per_day for weekday in range(7)},
                    **changes)


def item_stock(*lots):
    return ItemStock("ITM1", list(lots), set())


def flag_lots(*lots, baseline):
    return flag_item("ITM1", item_stock(*lots), baseline, AS_OF, CONFIG)


def make_store(tmp_path):
    """Eight weeks of steady 1.6 a day, all from one big undated lot, then an S1 lot of
    12 lb received on the as-of morning (day 56) that expires in 5 days."""
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.execute("INSERT INTO lot VALUES ('BASE', 'ITM1', 100000, ?, NULL, 1)",
                           (str(day(0)),))
        connection.execute("INSERT INTO lot VALUES ('S1', 'ITM1', 12, ?, ?, 1)",
                           (str(day(56)), str(day(61))))
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, 1.6, 1)",
                               [(str(day(n)),) for n in range(56)])
    return connection


def rows(connection, sql):
    return connection.execute(sql).fetchall()
