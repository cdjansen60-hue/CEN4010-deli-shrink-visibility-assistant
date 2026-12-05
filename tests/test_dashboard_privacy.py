"""Employee identifiers appear in no output (NFR-4, E10): not in what the page shows, not in the
audit log, and not anywhere in the database file."""
import csv
import dataclasses

import pytest

from src.access import add_user, authenticate
from src.db import connect
from src.generate_data import generate
from src.ingest import load_all
from src.interpreter import MockInterpreter, interpret_pending
from src.review import decide_event, record_action, review_flag, submit_note
from src.risk import run_risk
from src.views import (COMPARE_WEEK, action_log, exceptions_view, flag_basis, flag_list, notes_view)
from tests.dashboard_data import ACCESS, PASSWORD
from tests.risk_data import CONFIG


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("privacy")
    generate(folder / "feeds", n_items=12, weeks=26, seed=42)
    employees = {row["employee_id"] for row in csv.DictReader(open(folder / "feeds" / "discards.csv"))}
    db_path = folder / "deli.db"
    load_all(folder / "feeds", db_path)
    connection = connect(db_path)
    add_user(connection, "maria", "Maria Lopez", PASSWORD, "manager", "store-001", "deli")
    interpret_pending(connection, MockInterpreter(), CONFIG)
    run_risk(connection, CONFIG)
    user = authenticate(connection, ACCESS, "maria", PASSWORD)
    flags = flag_list(connection)
    review_flag(connection, ACCESS, user, flags.rows[0].flag_id, "dismissed", "Handled by hand.")
    record_action(connection, ACCESS, user, flags.rows[1].flag_id, "order_reduced", "Cut the order.")
    candidate = submit_note(connection, ACCESS, user, "Home game Friday.", MockInterpreter(), CONFIG)
    decide_event(connection, ACCESS, user, candidate.candidate_id, "confirm")
    connection.commit()
    return connection, db_path, employees


def all_text(value):
    if isinstance(value, str):
        yield value
    elif dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            yield from all_text(getattr(value, field.name))
    elif isinstance(value, (list, tuple, set)):
        for part in value:
            yield from all_text(part)
    elif isinstance(value, dict):
        for part in value.values():
            yield from all_text(part)


def test_the_generated_discards_really_carry_employee_ids(world):
    _, _, employees = world
    assert len(employees) >= 5 and all(e.startswith("E") for e in employees)


def test_no_employee_id_appears_in_any_view(world):
    connection, _, employees = world
    flags = flag_list(connection)
    views = [flags, flag_list(connection, compare=COMPARE_WEEK), notes_view(connection),
             exceptions_view(connection, status=None), action_log(connection)]
    views += [flag_basis(connection, row.flag_id) for row in flags.rows]
    text = "\n".join(part for view in views for part in all_text(view))
    assert len(text) > 1000
    assert not [e for e in employees if e in text]


def test_no_employee_id_is_in_the_audit_log_or_the_database(world):
    connection, db_path, employees = world
    audit = "\n".join(" ".join(map(str, row)) for row in connection.execute("SELECT * FROM audit_log"))
    assert audit and not [e for e in employees if e in audit]
    connection.close()
    raw = db_path.read_bytes()
    assert not [e for e in employees if e.encode() in raw]
