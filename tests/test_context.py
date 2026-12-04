import datetime as dt

from src.context import category, ensure_holidays, holiday_contexts, holiday_coverage
from src.db import connect, initialize

THANKSGIVING = dt.date(2026, 11, 26)


def make_store(tmp_path):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    return connection


def rows(connection, sql, args=()):
    return connection.execute(sql, args).fetchall()


def test_holidays_are_stored_on_the_day_itself_with_their_source(tmp_path):
    connection = make_store(tmp_path)
    ensure_holidays(connection, dt.date(2026, 5, 18), dt.date(2026, 12, 31))
    assert rows(connection, "SELECT type, value, source FROM context_signal "
                            "WHERE signal_date = '2026-11-26'") == [
        ("holiday", "Thanksgiving Day", "holidays package (US federal)")]
    # July 4, 2026 is a Saturday; the Friday "observed" day is not a separate signal.
    assert rows(connection, "SELECT value FROM context_signal WHERE signal_date = '2026-07-03'") == []
    assert rows(connection, "SELECT value FROM context_signal WHERE signal_date = '2026-07-04'") == [
        ("Independence Day",)]


def test_only_the_requested_range_is_stored_plus_one_day_either_side(tmp_path):
    connection = make_store(tmp_path)
    ensure_holidays(connection, dt.date(2026, 11, 25), dt.date(2026, 11, 27))
    assert rows(connection, "SELECT signal_date FROM context_signal") == [("2026-11-26",)]
    ensure_holidays(connection, dt.date(2026, 11, 27), dt.date(2026, 11, 28))
    assert rows(connection, "SELECT signal_date FROM context_signal") == [("2026-11-26",)]


def test_storing_the_same_holidays_twice_adds_nothing(tmp_path):
    connection = make_store(tmp_path)
    ensure_holidays(connection, dt.date(2026, 1, 1), dt.date(2026, 12, 31))
    count = rows(connection, "SELECT COUNT(*) FROM context_signal")
    ensure_holidays(connection, dt.date(2026, 1, 1), dt.date(2026, 12, 31))
    assert rows(connection, "SELECT COUNT(*) FROM context_signal") == count


def test_a_range_crossing_a_new_year_gets_both_years(tmp_path):
    connection = make_store(tmp_path)
    ensure_holidays(connection, dt.date(2026, 12, 20), dt.date(2027, 1, 5))
    assert rows(connection, "SELECT signal_date FROM context_signal ORDER BY signal_date") == [
        ("2026-12-25",), ("2027-01-01",)]


def test_each_date_has_one_category(tmp_path):
    connection = make_store(tmp_path)
    ensure_holidays(connection, dt.date(2026, 11, 20), dt.date(2026, 12, 1))
    contexts = holiday_contexts(connection, dt.date(2026, 11, 20), dt.date(2026, 12, 1))
    assert contexts[THANKSGIVING] == "Thanksgiving Day"
    assert contexts[THANKSGIVING - dt.timedelta(days=1)] == "before:Thanksgiving Day"
    assert contexts[THANKSGIVING + dt.timedelta(days=1)] == "after:Thanksgiving Day"
    assert contexts[dt.date(2026, 11, 22)] == "none"
    assert len(contexts) == 12


def test_a_date_that_is_a_holiday_keeps_its_own_name_over_before_and_after():
    names = {dt.date(2026, 1, 1): "A", dt.date(2026, 1, 2): "B"}
    assert category(dt.date(2026, 1, 1), names) == "A"          # also the day before B
    assert category(dt.date(2026, 1, 2), names) == "B"          # also the day after A
    assert category(dt.date(2025, 12, 31), names) == "before:A"


def test_a_day_between_two_holidays_is_labeled_as_the_day_before_the_later_one():
    names = {dt.date(2026, 1, 1): "A", dt.date(2026, 1, 3): "B"}
    assert category(dt.date(2026, 1, 2), names) == "before:B"       # also the day after A


def test_coverage_is_false_until_the_holidays_are_loaded(tmp_path):
    connection = make_store(tmp_path)
    first, last = dt.date(2026, 12, 20), dt.date(2027, 1, 5)
    assert not holiday_coverage(connection, first, last)
    ensure_holidays(connection, dt.date(2026, 12, 20), dt.date(2026, 12, 29))
    assert not holiday_coverage(connection, first, last)         # 2027 is still missing
    ensure_holidays(connection, first, last)
    assert holiday_coverage(connection, first, last)
