"""E4 on generated data: the backtest reports the model's error beside the baseline's, and
chooses the model only if it is no worse. Across seven runs (seeds 1 to 4 and 42 at 26
weeks, seed 7 at 52 and 79 weeks) the model's error was 8% to 14% below the baseline's, and
the 10th-to-90th interval held 75.5% to 81.8% of actual values."""
import pytest

from src.backtest import latest_backtest, run_backtest, store_backtest
from src.db import connect
from src.forecast import load_inputs
from src.generate_data import generate
from src.ingest import load_all
from src.pipeline_config import load_config
from src.stock import as_of_date, replay_all


@pytest.mark.parametrize("seed, weeks", [(42, 26), (7, 52)])
def test_the_backtest_reports_the_model_beside_the_baseline_and_picks_the_model(
        tmp_path, seed, weeks):
    config = load_config()
    feeds = tmp_path / "feeds"
    generate(feeds, n_items=40, weeks=weeks, seed=seed)
    load_all(feeds, tmp_path / "test.db")
    connection = connect(tmp_path / "test.db")
    try:
        as_of = as_of_date(connection)
        inputs = load_inputs(connection, replay_all(connection, as_of), as_of, config)
        result = run_backtest(inputs, as_of, config)
        store_backtest(connection, result)
        stored = latest_backtest(connection)
    finally:
        connection.close()

    assert result.cutoffs_scored == config.backtest_weeks
    assert result.item_days > 3000
    assert result.model_mae < 0.97 * result.baseline_mae          # observed 0.86 to 0.92
    assert result.model_scaled_mae < result.baseline_scaled_mae
    assert 0.65 <= result.interval_coverage <= 0.90               # observed 0.755 to 0.818
    assert result.chosen_source == "model"
    assert stored == result
