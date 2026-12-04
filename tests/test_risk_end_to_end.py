"""E3 end to end: generated data, ingested, then run through the replay, the baseline and the
risk engine. The hand calculations (S1: 4 lb unsold; S2: lot A 2 lb, lot B 0) assume demand
of exactly 1.6 and 2.0 lb a day. Here the forecast comes from noisy sales, so the projected
quantities are expected to land near, not on, the hand values. Over nine seeds S1 ranged
from 3.2 to 4.3 lb and lot A from 1.6 to 2.3 lb, and lot B was never flagged."""
import csv

import pytest

from src.db import connect
from src.generate_data import generate
from src.ingest import load_all
from src.pipeline_config import load_config
from src.risk import run_risk


def scenario_lines(feeds, as_of):
    """Line IDs of the hand-placed S1 and S2 lots, received on the as-of morning."""
    with open(feeds / "receiving.csv", newline="", encoding="utf-8") as csv_file:
        rows = [row for row in csv.DictReader(csv_file)
                if row["item_id"] in ("S1", "S2") and row["delivery_date"] == as_of.isoformat()]
    return {(row["item_id"], float(row["received_qty"])): row["line_id"] for row in rows}


@pytest.mark.parametrize("seed", [42, 2, 5])
def test_s1_and_s2_are_flagged_and_ranked_as_in_the_hand_calculations(tmp_path, seed):
    feeds = tmp_path / "feeds"
    generate(feeds, n_items=40, weeks=26, seed=seed)
    load_all(feeds, tmp_path / "test.db")
    connection = connect(tmp_path / "test.db")
    try:
        result = run_risk(connection, load_config())
    finally:
        connection.close()

    lines = scenario_lines(feeds, result.as_of)
    flags = {flag.line_id: flag for flag in result.flags}
    s1, lot_a = flags[lines[("S1", 12.0)]], flags[lines[("S2", 6.0)]]

    assert (s1.days_to_expiration, lot_a.days_to_expiration) == (5, 2)
    assert 3.0 <= s1.projected_unsold <= 5.0           # hand value 4.0
    assert 1.5 <= lot_a.projected_unsold <= 2.5        # hand value 2.0
    assert lines[("S2", 8.0)] not in flags             # lot B: hand value 0
    assert lot_a.rank < s1.rank                        # A expires first, so A ranks first
    assert [flag.rank for flag in result.flags] == list(range(1, len(result.flags) + 1))
    days = [flag.days_to_expiration for flag in result.flags]
    assert days == sorted(days)
