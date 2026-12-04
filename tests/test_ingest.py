"""Ingestion (C1) and the data store (C2): evidence E1 and E2, plus the data-handling rules.

Small hand-built feeds check each rule on its own. The generator's data checks that
every injected defect ends up where the design says. Ingestion only ever sees a copy
of the feed files, never truth/.
"""
import csv
import datetime as dt
import shutil
import sqlite3

import pytest

from src.db import connect
from src.generate_data import generate
from src.ingest import load_all

FEED_NAMES = ("items.csv", "receiving.csv", "sales.csv", "discards.csv")
DATA_TABLES = ("item", "lot", "sales_daily", "discard", "data_gap")


def write_feed(feed_dir, name, header, rows):
    with open(feed_dir / name, "w", newline="", encoding="utf-8") as feed_file:
        writer = csv.writer(feed_file)
        writer.writerow(header)
        writer.writerows(rows)


def day(offset):
    return (dt.date(2026, 6, 1) + dt.timedelta(days=offset)).isoformat()


def write_mini_feeds(feed_dir, receiving=None, sales=None, discards=None):
    """Two items, two days of history by default. Override a feed to test a rule."""
    feed_dir.mkdir(exist_ok=True)
    write_feed(feed_dir, "items.csv", ["item_id", "description", "selling_unit"],
               [["ITM1", "Sliced ham", "lb"], ["ITM2", "Rotisserie chicken", "ct"]])
    write_feed(feed_dir, "receiving.csv",
               ["line_id", "item_id", "delivery_date", "received_qty", "expiration_date"],
               receiving if receiving is not None
               else [["RCV1", "ITM1", day(0), "10", day(5)]])
    write_feed(feed_dir, "sales.csv", ["item_id", "sale_date", "qty_sold"],
               sales if sales is not None
               else [["ITM1", day(0), "2"], ["ITM1", day(1), "3"]])
    write_feed(feed_dir, "discards.csv",
               ["scan_id", "item_id", "discard_date", "qty", "employee_id"],
               discards if discards is not None else [["DSC1", "ITM1", day(1), "1", "E1001"]])


def query(db_path, sql, parameters=()):
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(sql, parameters).fetchall()
    finally:
        connection.close()


def exceptions_of(db_path, exception_type):
    return query(db_path, "SELECT record_ref, reason FROM exception WHERE type = ? ORDER BY id",
                 (exception_type,))


def table_contents(db_path):
    return {table: sorted(query(db_path, f"SELECT * FROM {table}")) for table in DATA_TABLES}


# ---------------------------------------------------------------------- E1
def test_two_line_delivery_is_stored_as_two_lots(tmp_path):
    write_mini_feeds(tmp_path / "feeds", receiving=[
        ["RCV1", "ITM1", day(0), "10", day(5)],
        ["RCV2", "ITM1", day(0), "6", day(8)]])
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    lots = query(db_path, "SELECT line_id, received_qty, receipt_date, expiration_date "
                          "FROM lot ORDER BY line_id")
    assert lots == [("RCV1", 10.0, day(0), day(5)), ("RCV2", 6.0, day(0), day(8))]


# ---------------------------------------------------------------------- E2
def test_missing_sales_day_is_a_gap_and_an_exception_never_a_zero(tmp_path):
    sales = [["ITM1", day(offset), "2"] for offset in (0, 1, 3, 4)]  # day 2 is missing
    write_mini_feeds(tmp_path / "feeds", sales=sales)
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT item_id, sale_date FROM data_gap") == [("ITM1", day(2))]
    assert query(db_path, "SELECT COUNT(*) FROM sales_daily WHERE sale_date = ?",
                 (day(2),)) == [(0,)]
    assert query(db_path, "SELECT COUNT(*) FROM sales_daily WHERE qty_sold = 0") == [(0,)]
    assert exceptions_of(db_path, "missing_sales_day") == [
        (f"ITM1|{day(2)}|{day(2)}", f"1 day of sales missing, {day(2)} to {day(2)}")]


def test_consecutive_missing_days_raise_one_exception_with_the_run_length(tmp_path):
    sales = [["ITM1", day(offset), "2"] for offset in (0, 1, 4)]  # days 2 and 3 are missing
    write_mini_feeds(tmp_path / "feeds", sales=sales)
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT sale_date FROM data_gap ORDER BY sale_date") == [
        (day(2),), (day(3),)]
    (record_ref, reason), = exceptions_of(db_path, "missing_sales_day")
    assert record_ref == f"ITM1|{day(2)}|{day(3)}"
    assert reason.startswith("2 consecutive days")


def test_an_item_that_stops_before_the_last_day_has_a_trailing_gap(tmp_path):
    sales = [["ITM1", day(offset), "2"] for offset in (0, 1, 2)]
    sales += [["ITM2", day(offset), "4"] for offset in (0, 1)]  # ITM2 misses day 2
    write_mini_feeds(tmp_path / "feeds", sales=sales)
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT item_id, sale_date FROM data_gap") == [("ITM2", day(2))]


def test_an_item_is_not_blamed_for_days_before_its_first_sale(tmp_path):
    sales = [["ITM1", day(offset), "2"] for offset in (0, 1, 2)]
    sales += [["ITM2", day(2), "4"]]  # ITM2 starts selling on day 2
    write_mini_feeds(tmp_path / "feeds", sales=sales)
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT COUNT(*) FROM data_gap") == [(0,)]


# --------------------------------------------------------- row-level errors
@pytest.mark.parametrize("bad_row, reason_part", [
    (["ITM1", day(2), "-4"], "qty_sold must be zero or more"),
    (["ITM1", day(2), "abc"], "qty_sold is not a number"),
    (["ITM1", day(2), "nan"], "qty_sold is not a finite number"),
    (["ITM1", "2026-13-45", "4"], "sale_date is not a valid"),
    (["", day(2), "4"], "item_id is blank"),
    (["ITM9", day(2), "4"], "unknown item_id: ITM9"),
])
def test_invalid_sales_row_is_rejected_and_the_rest_of_the_file_loads(
        tmp_path, bad_row, reason_part):
    good_rows = [["ITM1", day(0), "2"], ["ITM1", day(1), "3"], ["ITM1", day(3), "5"]]
    write_mini_feeds(tmp_path / "feeds", sales=good_rows[:2] + [bad_row] + good_rows[2:])
    db_path = tmp_path / "test.db"
    summary = load_all(tmp_path / "feeds", db_path)
    assert summary["sales"]["rows_loaded"] == 3
    assert summary["sales"]["rows_rejected"] == 1
    (record_ref, reason), = exceptions_of(db_path, "invalid_row")
    assert record_ref == "sales.csv:4"  # header is line 1
    assert reason_part in reason


def test_lot_without_an_expiration_date_is_stored_and_raised(tmp_path):
    write_mini_feeds(tmp_path / "feeds", receiving=[
        ["RCV1", "ITM1", day(0), "10", day(5)],
        ["RCV2", "ITM1", day(0), "6", ""]])
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT expiration_date FROM lot WHERE line_id = 'RCV2'") == [(None,)]
    assert exceptions_of(db_path, "missing_expiration")[0][0] == "receiving.csv:3"


def test_lot_with_an_unparseable_expiration_date_is_rejected(tmp_path):
    write_mini_feeds(tmp_path / "feeds", receiving=[["RCV1", "ITM1", day(0), "10", "soon"]])
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT COUNT(*) FROM lot") == [(0,)]
    assert "expiration_date" in exceptions_of(db_path, "invalid_row")[0][1]


def test_a_discard_for_an_unknown_item_is_rejected(tmp_path):
    write_mini_feeds(tmp_path / "feeds", discards=[["DSC1", "ITM9", day(1), "1", "E1001"]])
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    assert query(db_path, "SELECT COUNT(*) FROM discard") == [(0,)]
    assert "unknown item_id" in exceptions_of(db_path, "invalid_row")[0][1]


# ------------------------------------------------------------ file-level errors
def test_file_missing_a_required_column_is_rejected_as_a_whole(tmp_path):
    write_mini_feeds(tmp_path / "feeds")
    write_feed(tmp_path / "feeds", "sales.csv", ["item_id", "sale_date"],
               [["ITM1", day(0)], ["ITM1", day(1)]])
    db_path = tmp_path / "test.db"
    summary = load_all(tmp_path / "feeds", db_path)
    assert summary["sales"]["status"] == "rejected"
    assert query(db_path, "SELECT COUNT(*) FROM sales_daily") == [(0,)]
    assert exceptions_of(db_path, "file_error") == [
        ("sales.csv", "missing required columns: qty_sold")]
    assert summary["items"]["status"] == "loaded"  # the other files still load


def test_missing_file_is_rejected(tmp_path):
    write_mini_feeds(tmp_path / "feeds")
    (tmp_path / "feeds" / "discards.csv").unlink()
    db_path = tmp_path / "test.db"
    summary = load_all(tmp_path / "feeds", db_path)
    assert summary["discards"] == dict(status="rejected", reason="file not found")
    assert exceptions_of(db_path, "file_error") == [("discards.csv", "file not found")]


# ------------------------------------------------------ duplicates and conflicts
def test_loading_the_same_files_twice_changes_nothing(tmp_path):
    write_mini_feeds(tmp_path / "feeds", sales=[["ITM1", day(0), "2"], ["ITM1", day(2), "3"]])
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    before = (table_contents(db_path), query(db_path, "SELECT type, record_ref FROM exception"),
              query(db_path, "SELECT COUNT(*) FROM source_file"))
    summary = load_all(tmp_path / "feeds", db_path)
    after = (table_contents(db_path), query(db_path, "SELECT type, record_ref FROM exception"),
             query(db_path, "SELECT COUNT(*) FROM source_file"))
    assert before == after
    assert summary["sales"]["status"] == "skipped"


def test_same_key_with_different_values_keeps_the_original_and_raises_a_conflict(tmp_path):
    write_mini_feeds(tmp_path / "feeds", sales=[["ITM1", day(0), "2"], ["ITM1", day(1), "3"]])
    db_path = tmp_path / "test.db"
    load_all(tmp_path / "feeds", db_path)
    # A later file repeats day 0 unchanged and gives day 1 a different quantity.
    write_feed(tmp_path / "feeds", "sales.csv", ["item_id", "sale_date", "qty_sold"],
               [["ITM1", day(0), "2"], ["ITM1", day(1), "9"], ["ITM1", day(2), "4"]])
    summary = load_all(tmp_path / "feeds", db_path)
    assert summary["sales"]["rows_loaded"] == 1       # only day 2 is new
    assert summary["sales"]["rows_duplicate"] == 1    # day 0 identical
    assert summary["sales"]["rows_conflict"] == 1     # day 1 differs
    assert query(db_path, "SELECT qty_sold FROM sales_daily WHERE sale_date = ?",
                 (day(1),)) == [(3.0,)]
    (record_ref, reason), = exceptions_of(db_path, "conflict")
    assert record_ref == "sales.csv:3"
    assert "ITM1|" + day(1) in reason


# -------------------------------------------------------- the generator's data
@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    root = tmp_path_factory.mktemp("ingest")
    generate(root / "generated", n_items=12, weeks=12, seed=7)
    feeds = root / "feeds"
    feeds.mkdir()
    for name in FEED_NAMES:  # ingestion gets the feeds only, never truth/
        shutil.copy(root / "generated" / name, feeds / name)
    assert not (feeds / "truth").exists()
    db_path = root / "deli.db"
    summary = load_all(feeds, db_path)
    return dict(root=root, feeds=feeds, db_path=db_path, summary=summary)


def read_rows(path):
    with open(path, newline="", encoding="utf-8") as csv_file:
        return list(csv.DictReader(csv_file))


def injected_defects(generated, defect_type, feed=None):
    rows = read_rows(generated["root"] / "generated" / "truth" / "defects.csv")
    return [row for row in rows if row["defect_type"] == defect_type
            and (feed is None or row["feed"] == feed)]


def test_every_injected_malformed_row_is_rejected_in_its_own_feed(generated):
    for feed, file_name in (("sales", "sales.csv"), ("receiving", "receiving.csv"),
                            ("discards", "discards.csv")):
        expected = len(injected_defects(generated, "malformed_row", feed))
        raised = [ref for ref, _ in exceptions_of(generated["db_path"], "invalid_row")
                  if ref.startswith(file_name + ":")]
        assert len(raised) == expected, feed


def test_row_counts_match_the_feeds_minus_the_rejected_rows(generated):
    db_path = generated["db_path"]
    for feed, table in (("sales", "sales_daily"), ("receiving", "lot"), ("discards", "discard")):
        rows_in_file = len(read_rows(generated["feeds"] / f"{feed}.csv"))
        rejected = len(injected_defects(generated, "malformed_row", feed))
        assert query(db_path, f"SELECT COUNT(*) FROM {table}") == [(rows_in_file - rejected,)]


def test_every_injected_missing_expiration_is_stored_without_a_date_and_raised(generated):
    expected = injected_defects(generated, "missing_expiration")
    assert query(generated["db_path"],
                 "SELECT COUNT(*) FROM lot WHERE expiration_date IS NULL") == [(len(expected),)]
    assert len(exceptions_of(generated["db_path"], "missing_expiration")) == len(expected)


def test_injected_missing_and_rejected_sales_days_are_the_gaps(generated):
    """Removed days and rejected sales rows both leave a gap, except on an item's first day."""
    first_days = {row["item_id"]: row["first_history_day"] for row in read_rows(
        generated["root"] / "generated" / "truth" / "items_truth.csv")}
    removed = {row["row_key"] for row in injected_defects(generated, "missing_sales_day")}
    rejected = {row["row_key"] for row in injected_defects(generated, "malformed_row", "sales")}
    expected = {key for key in removed | rejected if key.split("|")[1] != first_days[key.split("|")[0]]}
    gaps = {f"{item_id}|{sale_date}" for item_id, sale_date in query(
        generated["db_path"], "SELECT item_id, sale_date FROM data_gap")}
    assert gaps == expected
    assert removed <= gaps
    for key in gaps:
        item_id, sale_date = key.split("|")
        assert query(generated["db_path"],
                     "SELECT COUNT(*) FROM sales_daily WHERE item_id = ? AND sale_date = ?",
                     (item_id, sale_date)) == [(0,)]


def test_discards_for_items_with_no_stock_are_stored_for_the_later_stock_check(generated):
    """Ingestion cannot see stock, so these load as ordinary discards (design decision D3)."""
    for defect in injected_defects(generated, "unmatched_discard"):
        assert query(generated["db_path"], "SELECT COUNT(*) FROM discard WHERE scan_id = ?",
                     (defect["row_key"],)) == [(1,)]


def test_the_s2_lots_arrive_as_two_lots_on_one_delivery_date(generated):
    """E1 on the generator's own data: S2 has two lines for one item on one day."""
    lots = query(generated["db_path"],
                 "SELECT received_qty, expiration_date FROM lot WHERE item_id = 'S2' "
                 "AND receipt_date = (SELECT MAX(receipt_date) FROM lot) ORDER BY received_qty")
    assert [quantity for quantity, _ in lots] == [6.0, 8.0]
    assert lots[0][1] != lots[1][1]


# ----------------------------------------------------------------- privacy
def test_no_employee_identifier_is_stored_anywhere(generated):
    employee_ids = {row["employee_id"] for row in read_rows(generated["feeds"] / "discards.csv")
                    if row["employee_id"]}
    assert employee_ids
    connection = connect(generated["db_path"])
    try:
        database_text = "\n".join(connection.iterdump())
        discard_columns = [row[1] for row in connection.execute("PRAGMA table_info(discard)")]
    finally:
        connection.close()
    assert "employee_id" not in discard_columns
    for employee_id in employee_ids:
        assert employee_id not in database_text
