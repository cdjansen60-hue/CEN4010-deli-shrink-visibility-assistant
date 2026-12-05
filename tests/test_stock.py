import datetime as dt

from src.db import connect, initialize
from src.stock import LotStock, as_of_date, replay_all, replay_item

START = dt.date(2026, 6, 1)


def day(n):
    return START + dt.timedelta(days=n)


def lot(line_id, qty, received, expires, item_id="ITM1"):
    return LotStock(line_id, item_id, qty, day(received),
                    None if expires is None else day(expires), qty)


def remaining(result):
    return {stock_lot.line_id: stock_lot.remaining for stock_lot in result.lots}


def exception_types(result):
    return [exception.type for exception in result.exceptions]


# ---------------------------------------------------------------- allocation
def test_sales_come_from_the_oldest_expiration_first_not_the_first_received():
    lots = [lot("L1", 10, 0, 8), lot("L2", 10, 1, 4)]    # L2 arrives later but expires sooner
    result = replay_item("ITM1", lots, {day(1): 3}, [], as_of=day(2))
    assert remaining(result) == {"L1": 10, "L2": 7}


def test_the_as_of_days_sales_are_not_counted_because_the_projection_counts_that_day():
    # A run for a past date has that day's sales loaded already. The projection subtracts the
    # day's demand, so the replay must stop before them or the day is counted twice.
    lots = [lot("L1", 20, 0, 9)]
    with_day = replay_item("ITM1", lots, {day(1): 3, day(2): 4, day(3): 5}, [], as_of=day(2))
    without = replay_item("ITM1", lots, {day(1): 3}, [], as_of=day(2))
    assert remaining(with_day) == remaining(without) == {"L1": 17}


def test_deliveries_and_discards_on_the_as_of_day_still_count():
    lots = [lot("L1", 5, 0, 2), lot("L2", 10, 2, 9)]       # L2 arrives the as-of morning
    result = replay_item("ITM1", lots, {day(0): 1, day(1): 1, day(2): 4}, [(day(2), "S1", 3)],
                         as_of=day(2))
    assert remaining(result) == {"L1": 0, "L2": 10}        # L1's leftover 3 scanned out that morning


def test_a_lot_with_nothing_sellable_on_the_as_of_morning_is_a_no_stock_day():
    result = replay_item("ITM1", [lot("L1", 2, 0, 9)], {day(0): 2, day(1): 7}, [], as_of=day(1))
    assert day(1) in result.no_stock_days and not exception_types(result)    # 7 sold on day 1: not counted


def test_a_sale_runs_over_into_the_next_lot():
    lots = [lot("A", 6, 0, 2), lot("B", 8, 0, 6)]         # the S2 lots
    result = replay_item("ITM1", lots, {day(0): 4, day(1): 4}, [], as_of=day(2))
    assert remaining(result) == {"A": 0, "B": 6}          # A: 4 + 2, then B: 2 more


def test_the_inputs_are_not_changed():
    lots = [lot("L1", 10, 0, 8)]
    replay_item("ITM1", lots, {day(0): 4}, [], as_of=day(1))
    assert lots[0].remaining == 10


# -------------------------------------------------------- expiration date
def test_a_lot_is_not_sellable_on_its_expiration_date():
    lots = [lot("L1", 5, 0, 2)]
    result = replay_item("ITM1", lots, {day(2): 1}, [], as_of=day(3))
    assert remaining(result) == {"L1": 5}                  # nothing was taken
    assert exception_types(result) == ["sales_exceed_stock"]
    assert result.exceptions[0].record_ref == f"ITM1|{day(2)}"


def test_the_leftover_is_discarded_from_the_expired_lot_on_its_expiration_date():
    lots = [lot("L1", 5, 0, 2)]
    result = replay_item("ITM1", lots, {day(0): 1, day(1): 1},
                         [(day(2), "D1", 3)], as_of=day(3))
    assert remaining(result) == {"L1": 0}
    assert result.exceptions == []


def test_a_discard_goes_to_the_oldest_lot_with_stock_even_if_it_is_expired():
    lots = [lot("OLD", 4, 0, 2), lot("NEW", 6, 0, 9)]
    result = replay_item("ITM1", lots, {}, [(day(3), "D1", 1)], as_of=day(4))
    assert remaining(result) == {"OLD": 3, "NEW": 6}


# ------------------------------------------------------------ discard errors
def test_a_discard_with_no_stock_is_not_counted_and_raises_an_exception():
    result = replay_item("ITM1", [lot("L1", 2, 0, 9)], {day(1): 2},
                         [(day(2), "SCAN7", 1)], as_of=day(3))
    assert remaining(result) == {"L1": 0}
    (exception,) = result.exceptions
    assert (exception.type, exception.record_ref) == ("unmatched_discard", "SCAN7")


def test_a_discard_larger_than_the_stock_takes_what_exists_and_reports_the_rest():
    result = replay_item("ITM1", [lot("L1", 1, 0, 9)], {}, [(day(1), "SCAN8", 3)],
                         as_of=day(2))
    assert remaining(result) == {"L1": 0}
    (exception,) = result.exceptions
    assert exception.type == "unmatched_discard"
    assert "2 had no stock" in exception.reason


# ------------------------------------------------------ lots with no expiration
def test_a_lot_with_no_expiration_date_is_used_last():
    lots = [lot("UNDATED", 5, 0, None), lot("DATED", 5, 1, 9)]   # undated arrived first
    result = replay_item("ITM1", lots, {day(1): 7}, [], as_of=day(2))
    assert remaining(result) == {"DATED": 0, "UNDATED": 3}
    assert result.exceptions == []


# --------------------------------------------------------------- no-stock days
def test_days_with_no_sellable_stock_are_listed():
    lots = [lot("L1", 2, 2, 4)]                  # received on day 2, expires day 4
    result = replay_item("ITM1", lots, {day(0): 0, day(2): 1}, [], as_of=day(6))
    # days 0 and 1: nothing received yet. Days 4 to 6: the lot is expired (1 unit left over).
    assert result.no_stock_days == {day(0), day(1), day(4), day(5), day(6)}


def test_a_day_the_stock_ran_out_is_listed_from_the_next_morning():
    lots = [lot("L1", 2, 0, 9)]
    result = replay_item("ITM1", lots, {day(0): 1, day(1): 1}, [], as_of=day(3))
    assert result.no_stock_days == {day(2), day(3)}


# ------------------------------------------------------------------- as of
def test_open_lots_include_the_as_of_morning_receipt_and_leave_out_expired_ones():
    lots = [lot("TODAY", 12, 5, 10), lot("EXPIRED", 3, 0, 5), lot("OLD", 4, 0, 7)]
    result = replay_item("ITM1", lots, {}, [], as_of=day(5))
    assert [stock_lot.line_id for stock_lot in result.open_lots(day(5))] == ["OLD", "TODAY"]


def test_an_item_with_no_rows_has_no_stock_and_no_days():
    result = replay_item("ITM1", [], {}, [], as_of=day(5))
    assert result.lots == [] and result.no_stock_days == set()


# --------------------------------------------------------------- data store
def make_store(tmp_path, lots=(), sales=(), discards=()):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.executemany("INSERT INTO lot VALUES (?, 'ITM1', ?, ?, ?, 1)", lots)
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, ?, 1)", sales)
        connection.executemany("INSERT INTO discard VALUES (?, 'ITM1', ?, ?, 1)", discards)
    return connection


def exceptions_in(connection):
    return connection.execute(
        "SELECT type, record_ref FROM exception ORDER BY id").fetchall()


def test_as_of_is_the_day_after_the_last_sales_day(tmp_path):
    connection = make_store(tmp_path, sales=[(str(day(0)), 1), (str(day(3)), 1)])
    assert as_of_date(connection) == day(4)


def test_replay_all_reads_the_store_and_returns_each_items_lots(tmp_path):
    connection = make_store(tmp_path,
                            lots=[("L1", 6, str(day(0)), str(day(5))),
                                  ("L2", 8, str(day(0)), None)],
                            sales=[(str(day(0)), 2), (str(day(1)), 2)])
    stock = replay_all(connection)
    assert remaining(stock["ITM1"]) == {"L1": 2, "L2": 8}
    assert [stock_lot.line_id for stock_lot in stock["ITM1"].open_lots(day(2))] == ["L1", "L2"]


def test_exceptions_are_written_once_even_if_the_replay_runs_again(tmp_path):
    connection = make_store(tmp_path,
                            lots=[("L1", 1, str(day(0)), str(day(9)))],
                            sales=[(str(day(0)), 1)],
                            discards=[("SCAN1", str(day(1)), 1)])
    replay_all(connection)
    replay_all(connection)
    assert exceptions_in(connection) == [("unmatched_discard", "SCAN1")]


def test_replay_all_on_an_empty_store_returns_nothing(tmp_path):
    connection = connect(tmp_path / "empty.db")
    initialize(connection)
    assert replay_all(connection) == {}
