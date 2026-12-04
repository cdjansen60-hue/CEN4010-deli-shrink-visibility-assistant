"""Check the baseline against the demand the generator injected (tests may read truth/).

The pipeline sees only sales, which are cut off on days the item ran out of stock. Skipping
those days (the replay knows them) should bring the baseline closer to the true demand than
counting them as zero.
"""
import csv
import datetime as dt
import statistics

import pytest

from src.baseline import baseline_all, baseline_item
from src.db import connect
from src.generate_data import generate
from src.ingest import load_all
from src.pipeline_config import load_config
from src.stock import replay_all


def read(path):
    with open(path, newline="", encoding="utf-8") as csv_file:
        return list(csv.DictReader(csv_file))


def ratios_to_true_demand(tmp_path, seed, weeks):
    """Per item and weekday: baseline divided by the true expected demand over the same
    last four weeks, both with and without skipping no-stock days."""
    config = load_config()
    feeds = tmp_path / "feeds"
    generate(feeds, n_items=40, weeks=weeks, seed=seed)
    load_all(feeds, tmp_path / "test.db")
    connection = connect(tmp_path / "test.db")
    try:
        stock = replay_all(connection)
        as_of = dt.date.fromisoformat(
            connection.execute("SELECT MAX(sale_date) FROM sales_daily").fetchone()[0]
        ) + dt.timedelta(days=1)
        skipping = baseline_all(connection, stock, as_of, config)
        sales, gaps = {}, {}
        for item_id, sale_date, qty in connection.execute(
                "SELECT item_id, sale_date, qty_sold FROM sales_daily"):
            sales.setdefault(item_id, {})[dt.date.fromisoformat(sale_date)] = qty
        for item_id, gap_date in connection.execute("SELECT item_id, sale_date FROM data_gap"):
            gaps.setdefault(item_id, set()).add(dt.date.fromisoformat(gap_date))
    finally:
        connection.close()

    window_start = as_of - dt.timedelta(days=config.baseline_weeks * 7)
    expected = {}
    for row in read(feeds / "truth" / "demand_truth.csv"):
        day = dt.date.fromisoformat(row["date"])
        if window_start <= day < as_of:
            expected.setdefault((row["item_id"], day.weekday()), []).append(
                float(row["expected_demand"]))

    rows = []
    for item_id, with_skip in skipping.items():
        if with_skip.status != "ok":
            continue
        counting_zeros = baseline_item(item_id, sales[item_id], set(), gaps.get(item_id, set()),
                                       as_of, config)
        for weekday in range(7):
            true_mean = statistics.mean(expected[(item_id, weekday)])
            rows.append((item_id,
                         with_skip.expected_by_weekday[weekday] / true_mean,
                         counting_zeros.expected_by_weekday[weekday] / true_mean))
    return rows


@pytest.mark.parametrize("seed, weeks", [(42, 26), (7, 52)])
def test_skipping_no_stock_days_brings_the_baseline_closer_to_true_demand(tmp_path, seed, weeks):
    rows = ratios_to_true_demand(tmp_path, seed, weeks)
    error_skipping = statistics.mean(abs(skip - 1) for _, skip, _ in rows)
    error_counting = statistics.mean(abs(zero - 1) for _, _, zero in rows)
    assert error_skipping < 0.8 * error_counting

    # The anchors S1 to S3 end their history with several no-stock days, the worst case.
    for anchor in ("S1", "S2", "S3"):
        mean_ratio = statistics.mean(skip for item_id, skip, _ in rows if item_id == anchor)
        assert 0.9 <= mean_ratio <= 1.1
