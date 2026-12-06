import datetime as dt

from src.baseline import baseline_all, baseline_item, longest_run
from src.db import connect, initialize
from src.pipeline_config import PipelineConfig
from src.stock import replay_all

CONFIG = PipelineConfig(baseline_weeks=4, min_history_weeks=4, horizon_cap_days=14,
                        flag_min_units=1, flag_fraction=0.10, gap_suppress_days=2,
                        min_training_weeks=8, level_weeks=8, backtest_weeks=8,
                        model_max_iterations=100,
                        random_seed=42,
                        event_window_back_days=1, event_window_ahead_days=14, rationale_max_chars=200,
                        interpreter_model="claude-opus-5-5",
                        calibration_lead_days=3, pattern_weeks=3, pattern_fraction=0.10)
START = dt.date(2026, 6, 1)          # a Monday


def day(n):
    return START + dt.timedelta(days=n)


def weekly_sales(weeks, pattern=lambda weekday, week: 10 + weekday):
    """One sales row per day for `weeks` full weeks; the value is pattern(weekday, week)."""
    return {day(7 * week + weekday): pattern(weekday, week)
            for week in range(weeks) for weekday in range(7)}


def run(sales, no_stock=(), gaps=(), weeks=8, config=CONFIG):
    return baseline_item("ITM1", sales, set(no_stock), set(gaps), day(7 * weeks), config)


# ------------------------------------------------------------------ the mean
def test_a_steady_weekly_pattern_is_returned_exactly():
    result = run(weekly_sales(8))
    assert result.status == "ok" and result.can_flag
    assert result.expected_by_weekday == {weekday: 10 + weekday for weekday in range(7)}
    assert result.demand_on(day(7 * 8 + 2)) == 12          # a future Wednesday


def test_only_the_last_four_same_weekdays_count():
    result = run(weekly_sales(8, lambda weekday, week: 100 * week))
    assert result.expected_by_weekday[0] == (400 + 500 + 600 + 700) / 4   # weeks 4 to 7


# ------------------------------------------------------- days that are skipped
def test_a_missing_day_is_skipped_and_an_earlier_weekday_takes_its_place():
    sales = weekly_sales(8, lambda weekday, week: 100 * week)
    del sales[day(7 * 7)]                                   # Monday of the last week is missing
    result = run(sales, gaps=[day(7 * 7)])
    assert result.expected_by_weekday[0] == (300 + 400 + 500 + 600) / 4
    assert result.expected_by_weekday[1] == (400 + 500 + 600 + 700) / 4   # Tuesday unchanged
    assert result.labels == ["1 missing sales day(s) skipped in the last 4 weeks"]
    assert result.can_flag


def test_a_day_with_no_stock_is_skipped_instead_of_counted_as_zero():
    sales = weekly_sales(8)
    sales[day(7 * 7 + 3)] = 0                               # a zero row on the last Thursday
    result = run(sales, no_stock=[day(7 * 7 + 3)])
    assert result.expected_by_weekday[3] == 13              # the zero was not averaged in


def test_a_zero_on_a_day_with_stock_is_real_demand_and_counts():
    sales = weekly_sales(8)
    sales[day(7 * 7 + 3)] = 0
    result = run(sales)
    assert result.expected_by_weekday[3] == (13 + 13 + 13 + 0) / 4


# --------------------------------------------------------- history and gaps
def test_under_four_weeks_of_history_gives_no_forecast():
    sales = {day(n): 5 for n in range(27)}                  # 27 days, as of day 27
    result = baseline_item("ITM1", sales, set(), set(), day(27), CONFIG)
    assert result.status == "insufficient_history" and not result.can_flag
    assert "27 days of history" in result.reason
    assert result.expected_by_weekday == {}


def test_exactly_four_weeks_of_history_is_enough():
    result = run(weekly_sales(4), weeks=4)
    assert result.status == "ok"


def test_an_item_with_no_sales_has_no_forecast():
    assert run({}).status == "insufficient_history"


def test_a_weekday_with_no_usable_value_gives_no_forecast():
    sales = weekly_sales(5)
    fridays = [day(7 * week + 4) for week in range(5)]
    result = run(sales, no_stock=fridays, weeks=5)
    assert result.status == "insufficient_history"
    assert "weekday" in result.reason


def test_two_consecutive_missing_days_inside_the_window_suppress_flags():
    result = run(weekly_sales(8), gaps=[day(52), day(53)])
    assert result.status == "ok" and result.suppress_flags and not result.can_flag
    assert "2 or more consecutive" in result.labels[0]


def test_two_missing_days_that_are_not_consecutive_do_not_suppress():
    result = run(weekly_sales(8), gaps=[day(50), day(52)])
    assert not result.suppress_flags
    assert result.labels == ["2 missing sales day(s) skipped in the last 4 weeks"]


def test_two_consecutive_missing_days_outside_the_window_do_not_suppress():
    result = run(weekly_sales(8), gaps=[day(10), day(11)])   # window starts at day 28
    assert not result.suppress_flags and result.labels == []


def test_longest_run_counts_consecutive_dates():
    assert longest_run(set()) == 0
    assert longest_run({day(0), day(2), day(3), day(4), day(9)}) == 3


# --------------------------------------------------------------- data store
def make_store(tmp_path, sales):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.execute("INSERT INTO lot VALUES ('L1', 'ITM1', 100000, ?, NULL, 1)",
                           (str(day(0)),))
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, ?, 1)",
                               [(str(date), qty) for date, qty in sales.items()])
    return connection


def exceptions_in(connection):
    return connection.execute(
        "SELECT type, record_ref, status FROM exception ORDER BY id").fetchall()


def test_baseline_all_raises_one_exception_for_a_short_history_and_resolves_it_later(tmp_path):
    connection = make_store(tmp_path, {day(n): 5 for n in range(20)})
    as_of = day(20)
    results = baseline_all(connection, replay_all(connection, as_of), as_of, CONFIG)
    results = baseline_all(connection, replay_all(connection, as_of), as_of, CONFIG)  # re-run
    assert results["ITM1"].status == "insufficient_history"
    assert exceptions_in(connection) == [("insufficient_history", "ITM1", "open")]

    with connection:                                         # more history arrives
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, 5, 1)",
                               [(str(day(n)),) for n in range(20, 40)])
    as_of = day(40)
    results = baseline_all(connection, replay_all(connection, as_of), as_of, CONFIG)
    assert results["ITM1"].status == "ok"
    assert exceptions_in(connection) == [("insufficient_history", "ITM1", "resolved")]


def test_baseline_all_uses_the_stock_replay_and_the_gap_table(tmp_path):
    sales = weekly_sales(8)
    del sales[day(7 * 7)]                                    # the last Monday is missing
    connection = make_store(tmp_path, sales)
    with connection:
        connection.execute("INSERT INTO data_gap VALUES ('ITM1', ?)", (str(day(7 * 7)),))
    as_of = day(56)
    result = baseline_all(connection, replay_all(connection, as_of), as_of, CONFIG)["ITM1"]
    assert result.status == "ok" and result.can_flag
    assert result.labels == ["1 missing sales day(s) skipped in the last 4 weeks"]


def test_sales_after_the_as_of_date_do_not_count_as_history():
    # A run for a past date has later sales loaded. An item whose first sale is after the as-of
    # date has no history at that date, and the reason must not read as a negative day count.
    later = {START + dt.timedelta(days=n): 5.0 for n in range(40, 80)}
    result = baseline_item("ITM1", later, set(), set(), START + dt.timedelta(days=31), CONFIG)
    assert result.status == "insufficient_history"
    assert result.reason == f"no sales history before {START + dt.timedelta(days=31)}"


def test_later_sales_do_not_change_a_baseline_with_enough_history():
    history = {START + dt.timedelta(days=n): 2.0 for n in range(0, 40)}
    as_of = START + dt.timedelta(days=35)
    with_later = {**history, **{START + dt.timedelta(days=n): 99.0 for n in range(35, 60)}}
    plain = baseline_item("ITM1", {d: q for d, q in history.items() if d < as_of}, set(), set(), as_of, CONFIG)
    assert baseline_item("ITM1", with_later, set(), set(), as_of, CONFIG) == plain


def test_a_first_sale_on_the_as_of_date_itself_is_not_history_yet():
    as_of = START + dt.timedelta(days=31)
    from_today = {as_of + dt.timedelta(days=n): 5.0 for n in range(0, 20)}
    assert baseline_item("ITM1", from_today, set(), set(), as_of, CONFIG).reason == (
        f"no sales history before {as_of}")

