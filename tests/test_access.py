import sqlite3

import pytest

from src.access import (PERMISSIONS, AccessConfig, AccessDenied, User, add_user, audit, authenticate,
                        authorize, hash_password, load_access_config, set_active, verify_password)
from src.db import connect, initialize

CONFIG = AccessConfig("store-001", "deli")
PASSWORD = "correct horse battery"


@pytest.fixture
def connection(tmp_path):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    add_user(connection, "maria", "Maria Lopez", PASSWORD, "manager", "store-001", "deli")
    add_user(connection, "sam", "Sam Reed", PASSWORD, "staff", "store-001", "deli")
    add_user(connection, "other", "Other Store", PASSWORD, "manager", "store-002", "deli")
    add_user(connection, "bakery", "Bakery Lead", PASSWORD, "manager", "store-001", "bakery")
    return connection


def audit_rows(connection, **where):
    sql = "SELECT username, action, outcome, detail FROM audit_log ORDER BY id"
    return [row for row in connection.execute(sql)
            if all(dict(zip(("username", "action", "outcome", "detail"), row))[k] == v
                   for k, v in where.items())]


# ------------------------------------------------------------------ passwords
def test_a_password_is_stored_only_as_a_salted_hash(connection):
    stored = connection.execute("SELECT password_hash FROM app_user WHERE username = 'maria'"
                                ).fetchone()[0]
    assert PASSWORD not in stored and stored.startswith("scrypt$")
    assert verify_password(PASSWORD, stored)
    assert not verify_password("wrong password", stored)
    assert hash_password(PASSWORD) != hash_password(PASSWORD)          # a fresh salt each time


def test_a_malformed_stored_hash_never_verifies():
    for stored in ("", "plain", "scrypt$1$2$3", "md5$a$b$c$d$e", "scrypt$x$8$1$zz$00"):
        assert not verify_password(PASSWORD, stored)


def test_the_password_appears_nowhere_in_the_database(connection, tmp_path):
    authenticate(connection, CONFIG, "maria", PASSWORD)
    with pytest.raises(AccessDenied):
        authenticate(connection, CONFIG, "maria", "a different wrong one")
    connection.close()
    raw = (tmp_path / "test.db").read_bytes()
    assert PASSWORD.encode() not in raw and b"a different wrong one" not in raw


# ------------------------------------------------------------------ accounts
def test_an_account_needs_a_valid_role_and_a_long_enough_password(connection):
    with pytest.raises(ValueError, match="role"):
        add_user(connection, "x", "X", PASSWORD, "owner", "store-001", "deli")
    with pytest.raises(ValueError, match="at least 8"):
        add_user(connection, "x", "X", "short", "staff", "store-001", "deli")
    with pytest.raises(ValueError, match="required"):
        add_user(connection, " ", "X", PASSWORD, "staff", "store-001", "deli")
    with pytest.raises(sqlite3.IntegrityError):                       # a name is used once
        add_user(connection, "maria", "Maria Again", PASSWORD, "staff", "store-001", "deli")


def test_the_shipped_access_config_names_one_store_and_department():
    config = load_access_config()
    assert (config.store_id, config.department) == ("store-001", "deli")


@pytest.mark.parametrize("text", ["store_id: s\n", "store_id: s\ndepartment: d\nextra: 1\n",
                                  "store_id: ''\ndepartment: d\n", "- a list\n"])
def test_a_bad_access_config_stops_the_load(tmp_path, text):
    path = tmp_path / "access.yaml"
    path.write_text(text)
    with pytest.raises(ValueError):
        load_access_config(path)


# ------------------------------------------------------------------ sign-in (E10)
def test_a_correct_sign_in_returns_the_user_and_is_logged(connection):
    user = authenticate(connection, CONFIG, "maria", PASSWORD)
    assert user == User("maria", "Maria Lopez", "manager", "store-001", "deli")
    assert ("maria", "sign_in", "allowed", "") in audit_rows(connection)


def test_wrong_password_unknown_user_and_inactive_user_are_denied_alike_and_logged(connection):
    set_active(connection, "sam", False)
    messages = []
    for name, password in (("maria", "wrong password!"), ("nobody", PASSWORD), ("sam", PASSWORD),
                           ("", ""), (None, None)):
        with pytest.raises(AccessDenied) as error:
            authenticate(connection, CONFIG, name, password)
        messages.append(str(error.value))
    assert set(messages) == {"Wrong username or password."}
    denied = [row for row in audit_rows(connection, action="sign_in") if row[2] == "denied"]
    assert len(denied) == 5


def test_an_account_assigned_elsewhere_is_denied(connection):
    for name in ("other", "bakery"):
        with pytest.raises(AccessDenied, match="not assigned"):
            authenticate(connection, CONFIG, name, PASSWORD)
        assert (name, "sign_in", "denied", "not assigned to this store and department") \
            in audit_rows(connection)


def test_the_unknown_and_known_user_paths_both_check_a_hash(connection, monkeypatch):
    # A wrong name must cost a hash check too, or the speed tells an attacker which names exist.
    calls = []
    real = verify_password
    monkeypatch.setattr("src.access.verify_password",
                        lambda password, stored: calls.append(stored) or real(password, stored))
    with pytest.raises(AccessDenied):
        authenticate(connection, CONFIG, "nobody", PASSWORD)
    with pytest.raises(AccessDenied):
        authenticate(connection, CONFIG, "maria", "wrong password!")
    assert len(calls) == 2
    assert all(stored.startswith("scrypt$") for stored in calls)     # a real hash both times


# ------------------------------------------------------------------ roles
def test_a_manager_may_do_everything_and_staff_may_only_view(connection):
    manager = authenticate(connection, CONFIG, "maria", PASSWORD)
    staff = authenticate(connection, CONFIG, "sam", PASSWORD)
    for permission, roles in PERMISSIONS.items():
        assert authorize(connection, CONFIG, manager, permission).username == "maria"
        if "staff" in roles:
            assert authorize(connection, CONFIG, staff, permission).username == "sam"
        else:
            with pytest.raises(AccessDenied, match="role"):
                authorize(connection, CONFIG, staff, permission)
    assert PERMISSIONS["view"] == ("manager", "staff")
    assert [p for p, roles in PERMISSIONS.items() if "staff" in roles] == ["view"]


def test_a_refused_action_is_logged_with_who_and_why(connection):
    staff = authenticate(connection, CONFIG, "sam", PASSWORD)
    with pytest.raises(AccessDenied):
        authorize(connection, CONFIG, staff, "refresh")
    assert ("sam", "refresh", "denied", "role staff may not do this") in audit_rows(connection)


def test_no_user_and_an_unknown_permission_are_refused(connection):
    with pytest.raises(AccessDenied):
        authorize(connection, CONFIG, None, "view")
    ghost = User("ghost", "Ghost", "manager", "store-001", "deli")
    with pytest.raises(AccessDenied):
        authorize(connection, CONFIG, ghost, "view")
    with pytest.raises(ValueError):
        authorize(connection, CONFIG, ghost, "make_coffee")


def test_the_role_comes_from_the_database_not_from_the_object_the_page_holds(connection):
    claims_manager = User("sam", "Sam Reed", "manager", "store-001", "deli")   # sam is staff
    with pytest.raises(AccessDenied):
        authorize(connection, CONFIG, claims_manager, "review")
    assert authorize(connection, CONFIG, claims_manager, "view").role == "staff"


def test_an_account_made_inactive_loses_access_at_once(connection):
    manager = authenticate(connection, CONFIG, "maria", PASSWORD)
    authorize(connection, CONFIG, manager, "review")
    set_active(connection, "maria", False)
    with pytest.raises(AccessDenied):
        authorize(connection, CONFIG, manager, "view")
    set_active(connection, "maria", True)
    assert authorize(connection, CONFIG, manager, "view").username == "maria"


def test_an_account_moved_to_another_department_loses_access(connection):
    manager = authenticate(connection, CONFIG, "maria", PASSWORD)
    with connection:
        connection.execute("UPDATE app_user SET department = 'bakery' WHERE username = 'maria'")
    with pytest.raises(AccessDenied):
        authorize(connection, CONFIG, manager, "view")


# ------------------------------------------------------------------ the audit log
def test_the_audit_log_refuses_change_and_removal(connection):
    audit(connection, "maria", "review", "L1", "reviewed")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("UPDATE audit_log SET username = 'someone else'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM audit_log")
    assert connection.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'review'"
                              ).fetchone()[0] == 1


def test_an_audit_row_has_a_time_and_long_text_is_cut(connection):
    audit(connection, "x" * 500, "act", "t" * 500, "d" * 5000)
    username, target, detail, at = connection.execute(
        "SELECT username, target, detail, at FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert (len(username), len(target), len(detail)) == (64, 200, 500)
    assert at.startswith("20") and "T" in at


def test_account_changes_made_at_the_command_line_are_logged(connection):
    set_active(connection, "sam", False)
    actions = [row[:2] for row in audit_rows(connection, username="command line")]
    assert ("command line", "add_user") in actions and ("command line", "deactivate") in actions
    with pytest.raises(ValueError):
        set_active(connection, "nobody", True)
