"""E5: an unconfirmed event leaves the forecast unchanged, and a confirmed one changes it as in S3.

Part one is the S3 hand calculation at engine level. Part two runs the real flow on generated
data (the mock interpreter, history confirmed as 'synthetic backfill', the S3 note held back).

Finding worth knowing: with the generator's S3 numbers (1.5 lb a day) the 9 lb lot is not
flagged even before the note, because its projected unsold is about zero. The report's S3
(flagged at 1 lb, clearing to 0) sits exactly on the 1 lb threshold, so it is shown here with
exact numbers rather than with noisy forecasts.
"""
import datetime as dt
import shutil
import statistics

import pytest

from src.db import connect
from src.generate_data import generate
from src.ingest import load_all
from src.interpreter import MockInterpreter, interpret_pending
from src.notes import confirm, reject
from src.pipeline_config import load_config
from src.risk import ModelForecast, flag_item, run_risk
from src.stock import as_of_date
from tests.forecast_data import WEEKDAY
from tests.risk_data import AS_OF, CONFIG, constant_demand, day, item_stock, lot


# ----------------------------------------------------- part one: S3 by hand, at engine level
def s3_forecast(event_confirmed):
    """A 9 lb lot's item sells 1.3 lb x the weekday multiplier a day. A confirmed home game
    lifts Thursday and Friday by 25% (the day before and the day of the Friday game)."""
    quantiles = {}
    for number in range(14):
        date = day(number)
        value = 1.3 * WEEKDAY[date.weekday()]
        if event_confirmed and date.weekday() in (3, 4):
            value *= 1.25
        quantiles[date] = (value * 0.9, value, value * 1.1)
    return ModelForecast(quantiles)


def s3_flags(event_confirmed):
    # The lot of 9 lb expires on the Sunday: Monday to Saturday (six days) are sellable.
    return flag_item("ITM1", item_stock(lot("S3", 9, 6)), constant_demand(0.0), AS_OF, CONFIG,
                     s3_forecast(event_confirmed))[0]


def test_s3_without_the_event_the_lot_is_flagged_just_over_the_threshold():
    # Monday to Saturday: 1.3 x (0.85 + 0.85 + 0.90 + 0.95 + 1.20 + 1.35) = 1.3 x 6.10 = 7.93 lb.
    # Unsold = 9 - 7.93 = 1.07 lb. Threshold = larger of 1 lb and 10% of 9 lb = 1.0 lb.
    (flag,) = s3_flags(event_confirmed=False)
    assert flag.projected_unsold == pytest.approx(1.07)
    assert flag.threshold == pytest.approx(1.0)


def test_s3_once_the_event_is_confirmed_the_projection_falls_and_the_flag_clears():
    # Thursday and Friday rise 25%: extra = 1.3 x 0.25 x (0.95 + 1.20) = 0.69875 lb,
    # so 9 - (7.93 + 0.69875) = 0.37125 lb, under the 1.0 lb threshold.
    assert s3_flags(event_confirmed=True) == []
    forecast = s3_forecast(event_confirmed=True)
    sold = sum(forecast.p50_on(day(number)) for number in range(6))
    assert 9 - sold == pytest.approx(0.37125)


# --------------------------------------------- part two: the real flow on generated data
@pytest.fixture(scope="module")
def feeds(tmp_path_factory):
    folder = tmp_path_factory.mktemp("e5")
    generate(folder / "feeds", n_items=40, weeks=26, seed=42)
    return folder / "feeds"


def prepare(tmp_path, feeds):
    """Load, interpret every note with the mock, confirm the history as synthetic backfill and
    leave the S3 note (dated on the as-of day) proposed. Returns (db path, s3 candidate id)."""
    db = tmp_path / "base.db"
    load_all(feeds, db)
    connection = connect(db)
    interpret_pending(connection, MockInterpreter(), load_config())
    as_of = as_of_date(connection)
    held = []
    for candidate_id, note_date in connection.execute(
            "SELECT e.id, n.note_date FROM event_candidate e JOIN note n USING (note_id) "
            "WHERE e.status = 'proposed'").fetchall():
        if note_date < as_of.isoformat():
            confirm(connection, candidate_id, "synthetic backfill", f"{note_date}T09:00:00+00:00")
        else:
            held.append(candidate_id)
    connection.close()
    assert len(held) == 1, "only the S3 note is dated on the as-of day"
    return db, held[0]


def snapshot(connection, run_id):
    forecast = {(item, date): values for item, date, *values in connection.execute(
        "SELECT item_id, forecast_date, baseline_qty, p10_qty, p50_qty, p90_qty FROM forecast "
        "WHERE run_id = ?", (run_id,))}
    flags = connection.execute(
        "SELECT line_id, projected_unsold_low, projected_unsold, projected_unsold_high, rank "
        "FROM flag WHERE run_id = ? ORDER BY rank", (run_id,)).fetchall()
    inputs = connection.execute("SELECT inputs FROM run WHERE id = ?", (run_id,)).fetchone()[0]
    return forecast, flags, inputs


@pytest.fixture(scope="module")
def three_worlds(tmp_path_factory, feeds):
    """The same data three ways: S3 proposed (then rejected), S3 never written, S3 confirmed.
    The backtest is stored on the first run and reused, so all runs share one model choice."""
    folder = tmp_path_factory.mktemp("worlds")
    config = load_config()
    db, s3 = prepare(folder, feeds)
    results = {}

    connection = connect(db)
    as_of = as_of_date(connection)
    results["proposed"] = snapshot(connection, run_risk(connection, config).run_id)
    connection.close()
    shutil.copy(db, folder / "absent.db")
    shutil.copy(db, folder / "confirmed.db")

    connection = connect(db)                                  # proposed, then rejected
    reject(connection, s3, "Dana", f"{as_of}T09:00:00+00:00")
    results["rejected"] = snapshot(connection, run_risk(connection, config).run_id)
    connection.close()

    connection = connect(folder / "absent.db")                # the note was never written
    with connection:
        connection.execute("DELETE FROM event_candidate WHERE id = ?", (s3,))
        connection.execute("DELETE FROM note WHERE note_date = ?", (as_of.isoformat(),))
    results["absent"] = snapshot(connection, run_risk(connection, config).run_id)
    connection.close()

    connection = connect(folder / "confirmed.db")             # confirmed on the as-of morning
    confirm(connection, s3, "Dana", f"{as_of}T09:00:00+00:00")
    results["confirmed"] = snapshot(connection, run_risk(connection, config).run_id)
    connection.close()
    results["as_of"] = as_of
    return results


def test_an_unconfirmed_event_leaves_the_forecast_and_flags_unchanged(three_worlds):
    proposed, rejected, absent = (three_worlds[name] for name in ("proposed", "rejected", "absent"))
    assert proposed[0] and proposed[1]                         # a real run: forecasts and flags
    assert proposed == rejected == absent                      # identical in every number


def test_a_confirmed_event_raises_only_the_days_it_covers(three_worlds):
    before, after = three_worlds["proposed"][0], three_worlds["confirmed"][0]
    assert before.keys() == after.keys()
    as_of = three_worlds["as_of"]
    event_days = {(as_of + dt.timedelta(days=3)).isoformat(),      # the day before the game
                  (as_of + dt.timedelta(days=4)).isoformat()}      # the game, on the Friday
    ratios = []
    for key, (baseline_a, p10_a, p50_a, p90_a) in before.items():
        baseline_b, p10_b, p50_b, p90_b = after[key]
        assert baseline_a == baseline_b                        # the baseline never uses events
        if key[1] in event_days:
            ratios.append(p50_b / p50_a)
            assert p10_b <= p50_b <= p90_b
        else:
            assert (p10_a, p50_a, p90_a) == (p10_b, p50_b, p90_b)
    assert len(ratios) >= 20
    assert sum(ratio > 1.0 for ratio in ratios) >= 0.9 * len(ratios)
    assert statistics.median(ratios) == pytest.approx(1.25, abs=0.1)         # injected +25%


def test_a_confirmed_event_never_increases_a_lots_projected_unsold(three_worlds):
    before = {line: unsold for line, _, unsold, _, _ in three_worlds["proposed"][1]}
    after = {line: unsold for line, _, unsold, _, _ in three_worlds["confirmed"][1]}
    assert set(after) <= set(before)                           # a flag may clear, none appears
    assert all(after[line] <= before[line] + 1e-9 for line in after)
    assert any(after[line] < before[line] - 1e-6 for line in after) or len(after) < len(before)


def test_the_run_record_counts_one_more_confirmed_event(three_worlds):
    def events(text):
        return int(text.split(" confirmed events")[0].split(", ")[-1])
    assert events(three_worlds["confirmed"][2]) == events(three_worlds["proposed"][2]) + 1
