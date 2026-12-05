"""The risk engine with the model forecast: ranges on flags, choosing the forecast source from
the backtest, and falling back to the baseline when the model is unavailable or fails."""
import pytest

from src import risk
from src.backtest import BacktestResult
from src.baseline import Baseline
from src.forecast import ModelUnavailable
from src.risk import ModelForecast, flag_item, main, run_risk
from tests.risk_data import (AS_OF, CONFIG, constant_demand, day, flag_lots, item_stock, lot,
                             make_store, rows)


def model_forecast(p10, p50, p90, **changes):
    return ModelForecast({day(n): (p10, p50, p90) for n in range(14)}, **changes)


def flag_with_model(*lots, forecast, baseline=None):
    return flag_item("ITM1", item_stock(*lots), baseline or constant_demand(0.0), AS_OF, CONFIG,
                     forecast)


# ----------------------------------------------------------- ranges on flags
def test_a_model_flag_gets_its_range_from_the_90th_and_10th_percentile_demand():
    # Lot of 12 lb, expires in 5 days (days 0 to 4 sellable). Demand per day: 10th 1.2,
    # 50th 1.6, 90th 2.0. Point: 12 - 5 x 1.6 = 4.0. Low: 12 - 5 x 2.0 = 2.0 (more demand,
    # less left). High: 12 - 5 x 1.2 = 6.0.
    flags, _, _ = flag_with_model(lot("S1", 12, 5), forecast=model_forecast(1.2, 1.6, 2.0))
    (flag,) = flags
    assert flag.projected_unsold == pytest.approx(4.0)
    assert flag.projected_unsold_low == pytest.approx(2.0)
    assert flag.projected_unsold_high == pytest.approx(6.0)
    assert flag.forecast_source == "model"


def test_the_point_projection_uses_the_models_50th_percentile_not_the_baseline():
    flags, _, _ = flag_with_model(lot("X", 10, 2), forecast=model_forecast(1.0, 2.0, 3.0),
                                  baseline=constant_demand(100.0))
    assert flags[0].projected_unsold == pytest.approx(6.0)        # 10 - 2 days x 2.0


def test_the_flag_decision_is_made_on_the_50th_percentile_not_on_the_range():
    # One sellable day. Threshold is 1.0 for a 10 lb lot.
    # 50th percentile demand 9.5: unsold 0.5, under the threshold, although the high is 5.0.
    flags, _, _ = flag_with_model(lot("X", 10, 1), forecast=model_forecast(5.0, 9.5, 10.0))
    assert flags == []
    # 50th percentile demand 8: unsold 2.0, flagged, although the low is 0.0.
    (flag,) = flag_with_model(lot("X", 10, 1), forecast=model_forecast(5.0, 8.0, 10.0))[0]
    assert flag.projected_unsold == pytest.approx(2.0)
    assert flag.projected_unsold_low == pytest.approx(0.0)
    assert flag.projected_unsold_high == pytest.approx(5.0)


@pytest.mark.parametrize("triple", [(1.0, 2.0, 3.0), (0.0, 0.0, 0.0), (2.0, 2.0, 2.0),
                                    (0.5, 3.0, 9.0), (1.9, 2.0, 2.1)])
def test_low_is_never_above_the_point_and_the_point_never_above_high(triple):
    flags, _, _ = flag_with_model(lot("X", 30, 6), forecast=model_forecast(*triple))
    for flag in flags:
        assert flag.projected_unsold_low <= flag.projected_unsold <= flag.projected_unsold_high


def test_a_baseline_flag_has_no_range_and_says_baseline():
    flags, _, _ = flag_lots(lot("X", 10, 1), baseline=constant_demand(2.0))
    assert flags[0].projected_unsold_low is None and flags[0].projected_unsold_high is None
    assert flags[0].forecast_source == "baseline"


def test_a_model_flag_is_labeled_when_context_signals_were_unavailable():
    flags, _, _ = flag_with_model(lot("X", 10, 1),
                                  forecast=model_forecast(1, 2, 3, context_available=False))
    assert flags[0].labels == ["context signals unavailable"]
    flags, _, _ = flag_with_model(lot("X", 10, 1), forecast=model_forecast(1, 2, 3))
    assert flags[0].labels == []


def test_the_baselines_data_checks_still_gate_an_item_when_the_model_supplies_the_numbers():
    short = Baseline("ITM1", "insufficient_history", "21 days of history")
    assert flag_with_model(lot("X", 10, 1), forecast=model_forecast(1, 2, 3), baseline=short)[0] == []
    suppressed = constant_demand(0.0, suppress_flags=True)
    flags, days, skipped = flag_with_model(lot("X", 10, 1), forecast=model_forecast(1, 2, 3),
                                           baseline=suppressed)
    assert flags == [] and len(days) == 1
    assert skipped == [("X", "flags_suppressed")]


# --------------------------------------------------- choosing the forecast source
class StubModel:
    """Stands in for a trained model: the same (10th, 50th, 90th) every day, at any item."""
    version = "hgb-q10-50-90@2026-07-27"
    training_window = "2026-06-01..2026-07-26"
    inputs_description = "stub inputs"

    def __init__(self, triple=(1.2, 1.6, 2.0), skip_items=()):
        self.triple, self.skip_items = triple, skip_items
        self.known_through_dates = []                # what each prediction was told it may know

    def predict(self, item_id, days, inputs, known_through=None):
        self.known_through_dates.append(known_through)
        return None if item_id in self.skip_items else [self.triple for _ in days]


def backtest_says(source, reason="model MAE 1.0 vs baseline MAE 2.0"):
    return lambda connection, inputs, as_of, config: BacktestResult(
        as_of, 8, 100, 1.0, 2.0, 0.1, 0.2, 0.8, source, reason)


def use_model(monkeypatch, model=None):
    monkeypatch.setattr(risk, "ensure_backtest", backtest_says("model"))
    monkeypatch.setattr(risk, "train_model", lambda inputs, cutoff, config: model or StubModel())


def run_on_store(tmp_path):
    connection = make_store(tmp_path)
    return connection, run_risk(connection, CONFIG)


def test_the_run_uses_the_model_when_the_backtest_chose_it_and_stores_the_range(
        tmp_path, monkeypatch):
    use_model(monkeypatch)
    connection, result = run_on_store(tmp_path)
    assert (result.forecast_source, result.forecast_reason) == (
        "model", "model MAE 1.0 vs baseline MAE 2.0")
    # S1 lot of 12 lb, expires in 5 days, as in the first test above.
    assert rows(connection, "SELECT line_id, forecast_source, projected_unsold_low, "
                            "projected_unsold, projected_unsold_high FROM flag") == [
        ("S1", "model", pytest.approx(2.0), pytest.approx(4.0), pytest.approx(6.0))]
    forecast = rows(connection, "SELECT forecast_date, baseline_qty, p10_qty, p50_qty, p90_qty, "
                                "model_version FROM forecast ORDER BY forecast_date")
    assert [row[0] for row in forecast] == [str(day(56 + n)) for n in range(5)]
    assert forecast[0][1:] == (pytest.approx(1.6), 1.2, 1.6, 2.0, "hgb-q10-50-90@2026-07-27")


def test_the_run_asks_the_model_for_events_confirmed_by_the_as_of_date(tmp_path, monkeypatch):
    # A run in mid-week uses the model trained at Monday's cutoff, but an event a manager
    # confirmed on Tuesday must still count on Wednesday: predictions are told the as-of date.
    model = StubModel()
    use_model(monkeypatch, model)
    run_on_store(tmp_path)
    assert model.known_through_dates and set(model.known_through_dates) == {day(56)}


def test_a_model_run_records_the_model_version_training_window_and_inputs(tmp_path, monkeypatch):
    use_model(monkeypatch)
    connection, _ = run_on_store(tmp_path)
    assert rows(connection, "SELECT forecast_source, model_version, training_window, inputs, "
                            "forecast_reason FROM run") == [
        ("model", "hgb-q10-50-90@2026-07-27", "2026-06-01..2026-07-26", "stub inputs",
         "model MAE 1.0 vs baseline MAE 2.0")]


def test_the_run_uses_the_baseline_when_the_model_lost_the_backtest_and_never_trains(
        tmp_path, monkeypatch):
    def must_not_train(inputs, cutoff, config):
        raise AssertionError("the model should not be trained")
    monkeypatch.setattr(risk, "ensure_backtest",
                        backtest_says("baseline", "model MAE 3.0 is higher than baseline MAE 2.0"))
    monkeypatch.setattr(risk, "train_model", must_not_train)
    connection, result = run_on_store(tmp_path)
    assert result.forecast_source == "baseline"
    assert rows(connection, "SELECT forecast_source, forecast_reason, model_version FROM run") == [
        ("baseline", "model MAE 3.0 is higher than baseline MAE 2.0", None)]
    assert rows(connection, "SELECT forecast_source, projected_unsold_low, projected_unsold_high "
                            "FROM flag") == [("baseline", None, None)]
    assert rows(connection, "SELECT DISTINCT p10_qty, p50_qty, model_version FROM forecast") == [
        (None, None, None)]


def test_a_model_that_fails_falls_back_to_the_labeled_baseline_and_queues_an_exception(
        tmp_path, monkeypatch):
    def broken(inputs, cutoff, config):
        raise RuntimeError("boom")
    monkeypatch.setattr(risk, "ensure_backtest", backtest_says("model"))
    monkeypatch.setattr(risk, "train_model", broken)
    connection, result = run_on_store(tmp_path)
    assert result.forecast_source == "baseline" and len(result.flags) == 1
    assert "failed" in result.forecast_reason and "boom" in result.forecast_reason
    assert rows(connection, "SELECT type, record_ref, status FROM exception "
                            "WHERE type = 'model_failure'") == [("model_failure", str(day(56)), "open")]
    run_risk(connection, CONFIG)                               # the same failure again
    assert rows(connection, "SELECT COUNT(*) FROM exception WHERE type = 'model_failure'") == [(1,)]
    assert rows(connection, "SELECT forecast_source FROM run") == [("baseline",), ("baseline",)]


def test_a_failing_backtest_also_falls_back_to_the_baseline(tmp_path, monkeypatch):
    def broken(connection, inputs, as_of, config):
        raise ValueError("bad backtest")
    monkeypatch.setattr(risk, "ensure_backtest", broken)
    connection, result = run_on_store(tmp_path)
    assert result.forecast_source == "baseline" and "bad backtest" in result.forecast_reason
    assert rows(connection, "SELECT COUNT(*) FROM exception WHERE type = 'model_failure'") == [(1,)]


def test_too_little_history_gives_the_baseline_and_a_reason_but_no_exception(
        tmp_path, monkeypatch):
    def unavailable(inputs, cutoff, config):
        raise ModelUnavailable("30 days of history before the cutoff, at least 56 needed")
    monkeypatch.setattr(risk, "ensure_backtest", backtest_says("model"))
    monkeypatch.setattr(risk, "train_model", unavailable)
    connection, result = run_on_store(tmp_path)
    assert result.forecast_source == "baseline"
    assert result.forecast_reason.startswith("model unavailable: 30 days of history")
    assert rows(connection, "SELECT COUNT(*) FROM exception WHERE type = 'model_failure'") == [(0,)]


def test_with_no_stubs_eight_weeks_of_history_is_too_little_for_a_backtest(tmp_path):
    connection, result = run_on_store(tmp_path)
    assert result.forecast_source == "baseline"
    assert "too little history" in result.forecast_reason
    assert rows(connection, "SELECT chosen_source FROM backtest") == [("baseline",)]


def test_an_item_the_model_has_no_forecast_for_uses_the_baseline_while_the_run_uses_the_model(
        tmp_path, monkeypatch):
    use_model(monkeypatch, StubModel(skip_items=("ITM1",)))
    connection, result = run_on_store(tmp_path)
    assert result.forecast_source == "model"
    assert rows(connection, "SELECT forecast_source, projected_unsold_low FROM flag") == [
        ("baseline", None)]
    assert rows(connection, "SELECT DISTINCT model_version, p50_qty FROM forecast") == [(None, None)]


def test_the_command_shows_the_forecast_source_and_each_flags_range(
        tmp_path, monkeypatch, capsys):
    use_model(monkeypatch)
    make_store(tmp_path).close()
    monkeypatch.setattr("sys.argv", ["risk", "--db", str(tmp_path / "test.db")])
    main()
    output = capsys.readouterr().out
    assert "Forecast: model (model MAE 1.0 vs baseline MAE 2.0)" in output
    assert "projected unsold 4.00 [2.00 to 6.00] (threshold 1.20)" in output
