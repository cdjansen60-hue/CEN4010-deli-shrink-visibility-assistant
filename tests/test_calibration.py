"""Weekly calibration and recurring patterns (FR-10, E8, S5), on a hand-built store with exact
numbers. Runs and their lot projections are written directly, so each test controls exactly what
the manager was shown and when."""
import dataclasses
import datetime as dt

import pytest

from src.calibration import calibrate, week_start, weeks_to_calibrate
from src.db import connect, initialize
from src.pipeline import run_pipeline
from tests.dashboard_data import build_store
from tests.risk_data import CONFIG, day

W1 = dt.date(2026, 11, 2)                     # a Monday


def d(n, start=W1):
    return start + dt.timedelta(days=n)


class Store:
    def __init__(self, tmp_path):
        self.c = connect(tmp_path / "cal.db")
        initialize(self.c)
        self.c.execute("INSERT INTO source_file (id, path, status, loaded_at) VALUES (1, 'x', 'loaded', 'now')")
        for item, name, unit in (("ITM1", "Turkey", "lb"), ("ITM2", "Roast beef", "lb"), ("ITM3", "Egg roll", "ct")):
            self.c.execute("INSERT INTO item VALUES (?, ?, ?, 1)", (item, name, unit))
        self.scans = 0

    def lot(self, line_id, qty, received, expires, item="ITM1"):
        self.c.execute("INSERT INTO lot VALUES (?, ?, ?, ?, ?, 1)", (line_id, item, qty, str(received), str(expires)))

    def discard(self, qty, on, item="ITM1"):
        self.scans += 1
        scan = f"DSC{self.scans:04d}"
        self.c.execute("INSERT INTO discard VALUES (?, ?, ?, ?, 1)", (scan, item, str(on), qty))
        return scan

    def run(self, as_of, projections=()):
        """A stored run with lot projections: {line_id: projected unsold, or None for no projection}."""
        run_id = self.c.execute("INSERT INTO run (as_of, started_at, forecast_source) VALUES (?, 'now', 'model')",
                                (str(as_of),)).lastrowid
        for line_id, unsold in dict(projections).items():
            item = self.c.execute("SELECT item_id FROM lot WHERE line_id = ?", (line_id,)).fetchone()[0]
            self.c.execute(
                "INSERT INTO lot_projection (run_id, line_id, item_id, estimated_stock, projected_unsold, "
                "status, forecast_source) VALUES (?, ?, ?, 10, ?, ?, 'model')",
                (run_id, line_id, item, unsold, "projected" if unsold is not None else "beyond_horizon"))
        self.c.commit()
        return run_id

    def calibrate(self, as_of, config=CONFIG):
        return calibrate(self.c, as_of, config)

    def row(self, week, item="ITM1"):
        return self.c.execute(
            "SELECT projected_qty, discarded_qty, variance, received_qty, over, lots_expired, lots_projected, "
            "lead_days FROM calibration WHERE week_start = ? AND item_id = ?", (str(week), item)).fetchone()

    def lots(self, week):
        return self.c.execute("SELECT line_id, projected_unsold, basis, from_run_id FROM calibration_lot "
                              "WHERE week_start = ? ORDER BY line_id", (str(week),)).fetchall()

    def patterns(self):
        return self.c.execute("SELECT item_id, first_week, last_week, weeks, total_discarded "
                              "FROM recurring_pattern ORDER BY item_id, first_week").fetchall()


@pytest.fixture
def s(tmp_path):
    return Store(tmp_path)


# ------------------------------------------------------------------ the S5 case (E8)
def test_s5_four_pounds_projected_five_discarded_is_a_one_pound_variance(s):
    s.lot("S1", 12, d(-4), d(4))                         # expires Friday of week 1
    s.run(d(0), {"S1": 6.0})
    first = s.run(d(1), {"S1": 4.0})                     # 3 days before it expires: the one used
    s.run(d(3), {"S1": 0.5})                             # later: ignored
    s.discard(5.0, d(4))
    assert s.calibrate(d(7)) == [W1]
    assert s.row(W1) == (4.0, 5.0, 1.0, 0.0, 1, 1, 1, 3)
    assert s.lots(W1) == [("S1", 4.0, "projected", first)]


def test_with_no_run_on_the_lead_day_the_latest_earlier_run_is_used(s):
    s.lot("S1", 12, d(-4), d(4))
    used = s.run(d(0), {"S1": 6.0})
    s.run(d(2), {"S1": 3.0})                             # after the lead day (day 1)
    s.calibrate(d(7))
    assert s.lots(W1) == [("S1", 6.0, "projected", used)]


def test_a_lot_the_run_saw_with_no_stock_left_counts_as_nothing_expected(s):
    s.lot("S1", 12, d(-4), d(4))
    run = s.run(d(0))                                    # the lot existed but had no stock
    s.calibrate(d(7))
    assert s.lots(W1) == [("S1", 0.0, "no_stock", run)]
    assert s.row(W1)[:3] == (0.0, 0.0, 0.0) and s.row(W1)[5:7] == (1, 1)


def test_a_lot_without_a_projection_is_not_counted_as_zero(s):
    s.lot("S1", 12, d(-4), d(4))
    s.lot("S2", 8, d(-4), d(5))
    s.lot("LATE", 5, d(1), d(6))                         # received after the lead-day run
    run = s.run(d(0), {"S1": None, "S2": 2.0})           # S1: beyond the horizon then
    s.discard(3.0, d(5))
    s.calibrate(d(7))
    assert s.lots(W1) == [("LATE", None, "not_projected", run), ("S1", None, "not_projected", run),
                          ("S2", 2.0, "projected", run)]
    assert s.row(W1) == (2.0, 3.0, 1.0, 5.0, 1, 3, 1, 3)


def test_a_lot_with_no_run_early_enough_says_so(s):
    s.lot("S1", 12, d(-4), d(1))                         # its lead day is the Friday before week 1
    s.run(d(0))
    s.calibrate(d(7))
    assert s.lots(W1) == [("S1", None, "no_run", None)]
    assert s.row(W1)[0] is None and s.row(W1)[2] is None


def test_discards_are_bucketed_monday_to_sunday_by_scan_date(s):
    s.run(d(0))
    s.discard(1.0, d(0)); s.discard(2.0, d(6))           # Monday and Sunday of week 1
    s.discard(4.0, d(7)); s.discard(8.0, d(-1))          # the next Monday, the Sunday before
    s.calibrate(d(14))
    assert s.row(W1)[1] == 3.0 and s.row(d(7))[1] == 4.0


def test_an_item_with_discards_but_no_expiring_lot_has_no_projection(s):
    s.run(d(0))
    s.discard(2.0, d(2), item="ITM2")
    s.calibrate(d(7))
    assert s.row(W1, "ITM2") == (None, 2.0, None, 0.0, 1, 0, 0, 3)
    assert s.row(W1, "ITM3") is None                     # nothing expired, nothing discarded


def test_projections_add_up_across_an_items_lots(s):
    s.lot("A", 10, d(-4), d(3)); s.lot("B", 10, d(-2), d(6)); s.lot("C", 10, d(-2), d(6), item="ITM2")
    s.run(d(0), {"A": 1.5}); s.run(d(3), {"B": 2.5, "C": 9.0})
    s.discard(1.0, d(3)); s.discard(1.0, d(6))
    s.calibrate(d(7))
    assert s.row(W1)[:3] == (4.0, 2.0, -2.0)             # more was expected than was thrown out
    assert s.row(W1, "ITM2")[:3] == (9.0, 0.0, -9.0)


# ------------------------------------------------------------------ which weeks, and only once
def test_only_completed_weeks_are_calibrated(s):
    s.run(d(0))
    assert s.calibrate(d(6)) == []                       # on Sunday, week 1 is not over yet
    assert s.calibrate(d(7)) == [W1]
    assert s.calibrate(d(20)) == [d(7)]                  # week 3 is not over on its Saturday


def test_the_first_week_is_the_first_full_week_after_the_earliest_run(s):
    s.run(d(1))                                          # a Tuesday
    assert weeks_to_calibrate(s.c, d(21)) == [d(7), d(14)]
    assert weeks_to_calibrate(s.c, d(13)) == []                 # week 2 ends on day 13


def test_nothing_is_calibrated_before_any_run(s):
    assert s.calibrate(d(30)) == [] and s.c.execute("SELECT COUNT(*) FROM calibration").fetchone()[0] == 0


def test_a_week_is_stored_once_and_never_recomputed(s):
    s.lot("S1", 12, d(-4), d(4))
    s.run(d(0), {"S1": 4.0})
    s.discard(5.0, d(4))
    s.calibrate(d(7))
    s.discard(9.0, d(5))                                 # a late scan for a week already stored
    assert s.calibrate(d(8)) == []
    assert s.row(W1)[:3] == (4.0, 5.0, 1.0)
    assert s.c.execute("SELECT COUNT(*) FROM calibration").fetchone()[0] == 1


def test_an_empty_week_is_recorded_so_it_is_not_calibrated_again(s):
    s.run(d(0))
    assert s.calibrate(d(7)) == [W1]                     # nothing expired, nothing discarded
    assert s.calibrate(d(14)) == [d(7)]
    assert [w for (w,) in s.c.execute("SELECT week_start FROM calibration_week ORDER BY 1")] == [
        str(W1), str(d(7))]
    assert s.c.execute("SELECT COUNT(*) FROM calibration").fetchone()[0] == 0


def test_a_run_with_an_earlier_date_calibrates_nothing_new(s):
    s.run(d(0))
    s.discard(1.0, d(2))
    assert s.calibrate(d(15)) == [W1, d(7)]
    assert s.calibrate(d(3)) == []
    assert [w for (w,) in s.c.execute("SELECT week_start FROM calibration_week ORDER BY 1")] == [str(W1), str(d(7))]


def test_week_start_is_the_monday():
    assert [week_start(d(n)) for n in (0, 3, 6, 7)] == [W1, W1, W1, d(7)]


# ------------------------------------------------------------------ recurring patterns
def over_weeks(s, item, weeks, qty=2.0, received=10.0):
    """Discard `qty` and receive `received` in each listed week (week numbers from W1)."""
    scans = []
    for n in weeks:
        s.lot(f"{item}-R{n}", received, d(7 * n + 1), d(7 * n + 40), item=item)
        scans.append(s.discard(qty, d(7 * n + 2), item=item))
    return scans


def test_three_over_weeks_in_a_row_are_a_pattern_linked_to_their_scans(s):
    s.run(d(0))
    scans = over_weeks(s, "ITM2", [0, 1, 2])
    s.calibrate(d(21))
    assert s.patterns() == [("ITM2", str(W1), str(d(14)), 3, 6.0)]
    linked = [r[0] for r in s.c.execute("SELECT scan_id FROM pattern_discard ORDER BY scan_id")]
    assert linked == scans


def test_two_over_weeks_are_not_a_pattern_and_a_gap_breaks_a_run(s):
    s.run(d(0))
    over_weeks(s, "ITM2", [0, 1, 3, 4])
    s.calibrate(d(35))
    assert s.patterns() == []


def test_a_fourth_week_extends_the_pattern_rather_than_adding_one(s):
    s.run(d(0))
    over_weeks(s, "ITM2", [0, 1, 2])
    s.calibrate(d(21))
    over_weeks(s, "ITM2", [3])
    s.calibrate(d(28))
    assert s.patterns() == [("ITM2", str(W1), str(d(21)), 4, 8.0)]
    assert s.c.execute("SELECT COUNT(*) FROM pattern_discard").fetchone()[0] == 4


def test_two_separate_runs_for_one_item_are_two_patterns(s):
    s.run(d(0))
    over_weeks(s, "ITM2", [0, 1, 2, 4, 5, 6])
    s.calibrate(d(49))
    assert [p[1:4] for p in s.patterns()] == [(str(W1), str(d(14)), 3), (str(d(28)), str(d(42)), 3)]


def test_the_threshold_is_the_larger_of_one_unit_and_a_tenth_of_the_weeks_receipts(s):
    s.run(d(0))
    over_weeks(s, "ITM1", [0, 1, 2], qty=1.9, received=20.0)    # under 10% of 20: not over
    over_weeks(s, "ITM2", [0, 1, 2], qty=0.9, received=5.0)     # under one unit: not over
    over_weeks(s, "ITM3", [0, 1, 2], qty=2.0, received=20.0)    # exactly 10%: over
    s.calibrate(d(21))
    assert [p[0] for p in s.patterns()] == ["ITM3"]
    assert [r[0] for r in s.c.execute("SELECT over FROM calibration WHERE item_id = 'ITM1'")] == [0, 0, 0]


def test_pattern_settings_come_from_the_config(s):
    s.run(d(0))
    over_weeks(s, "ITM2", [0, 1])
    s.calibrate(d(14), dataclasses.replace(CONFIG, pattern_weeks=2))
    assert len(s.patterns()) == 1
    s.c.execute("DELETE FROM pattern_discard"); s.c.execute("DELETE FROM recurring_pattern")
    s.c.execute("DELETE FROM calibration_lot"); s.c.execute("DELETE FROM calibration")
    s.c.execute("DELETE FROM calibration_week")
    s.calibrate(d(14), dataclasses.replace(CONFIG, pattern_fraction=0.5))      # 2 of 10 is under half
    assert s.patterns() == []


def test_no_table_ties_a_discard_to_a_lot(s):
    columns = {table: [r[1] for r in s.c.execute(f"PRAGMA table_info({table})")]
               for table in ("calibration", "recurring_pattern", "pattern_discard")}
    assert "line_id" not in columns["calibration"] and "scan_id" not in columns["calibration"]
    assert "line_id" not in columns["recurring_pattern"] + columns["pattern_discard"]
    assert "scan_id" not in [r[1] for r in s.c.execute("PRAGMA table_info(calibration_lot)")]


# ------------------------------------------------------------------ run by the engine
def test_a_pipeline_run_calibrates_the_week_that_just_completed(tmp_path):
    connection = build_store(tmp_path)
    run_pipeline(connection, CONFIG, as_of=day(49))            # a Monday
    assert connection.execute("SELECT COUNT(*) FROM calibration_week").fetchone()[0] == 0
    run_pipeline(connection, CONFIG, as_of=day(56))            # the next Monday
    weeks = [w for (w,) in connection.execute("SELECT week_start FROM calibration_week")]
    assert weeks == [str(day(49))]
