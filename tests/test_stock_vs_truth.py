"""Compare the stock replay with the generator's own per-lot bookkeeping.

Tests may read truth/; the pipeline may not. The replay sees only the feeds, so it can be
wrong only where a defect was injected into them. A lost sale or a lost delivery leaves the
estimate wrong for that item from then on (known limit), so the checks below only demand
exactness on items with no injected defect.
"""
import csv

import pytest

from src.db import connect
from src.generate_data import generate
from src.ingest import load_all
from src.stock import replay_all


def read(path):
    with open(path, newline="", encoding="utf-8") as csv_file:
        return list(csv.DictReader(csv_file))


def items_with_injected_defects(truth_dir):
    """Item IDs that have an injected defect in any feed, found through the truth files
    because a damaged feed row may have lost its item ID. An injected discard (one with no
    stock behind it) is left out: it adds an exception, not a stock change."""
    lots = {row["line_id"]: row["item_id"] for row in read(truth_dir / "lots_truth.csv")}
    discard_source = {row["scan_id"]: row["source_lines"]
                      for row in read(truth_dir / "discards_truth.csv")}
    touched = set()
    for defect in read(truth_dir / "defects.csv"):
        key = defect["row_key"]
        if defect["feed"] == "receiving":
            touched.add(lots[key])
        elif defect["feed"] == "sales":
            touched.add(key.split("|")[0])
        elif discard_source.get(key):
            touched.add(lots[discard_source[key].split(":")[0]])
    return touched


def generate_load_and_replay(tmp_path, seed, weeks):
    feeds = tmp_path / "feeds"
    generate(feeds, n_items=40, weeks=weeks, seed=seed)
    load_all(feeds, tmp_path / "test.db")
    connection = connect(tmp_path / "test.db")
    try:
        stock = replay_all(connection)
        unmatched = {row[0] for row in connection.execute(
            "SELECT record_ref FROM exception WHERE type = 'unmatched_discard'")}
    finally:
        connection.close()
    return feeds, stock, unmatched


@pytest.mark.parametrize("seed, weeks", [(42, 26), (7, 52)])
def test_the_replay_matches_the_generator_wherever_no_defect_was_injected(tmp_path, seed, weeks):
    feeds, stock, _ = generate_load_and_replay(tmp_path, seed, weeks)
    truth_remaining = {row["line_id"]: float(row["remaining"])
                       for row in read(feeds / "truth" / "lots_truth.csv")}
    mismatched_items = {item_id for item_id, item_stock in stock.items()
                        for stock_lot in item_stock.lots
                        if abs(stock_lot.remaining - truth_remaining[stock_lot.line_id]) > 1e-6}

    assert mismatched_items <= items_with_injected_defects(feeds / "truth")
    assert len(stock) > 40 and len(mismatched_items) < len(stock) / 2   # most items match


@pytest.mark.parametrize("seed", [42, 2, 3])
def test_an_injected_discard_with_no_stock_is_caught_on_items_with_no_other_defect(tmp_path, seed):
    feeds, _, unmatched = generate_load_and_replay(tmp_path, seed, 26)
    touched = items_with_injected_defects(feeds / "truth")
    item_of_scan = {row["scan_id"]: row["item_id"] for row in read(feeds / "discards.csv")}
    injected = [row["row_key"] for row in read(feeds / "truth" / "defects.csv")
                if row["defect_type"] == "unmatched_discard"]
    on_clean_items = [scan_id for scan_id in injected if item_of_scan[scan_id] not in touched]

    assert on_clean_items                       # these seeds do have such cases
    assert set(on_clean_items) <= unmatched
