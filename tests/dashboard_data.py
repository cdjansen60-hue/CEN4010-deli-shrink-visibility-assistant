"""A small store with two items for the dashboard tests: ITM1 (S1, 12 lb, 5 days left) and ITM2
(T1, 10 lb, 4 days left), 56 days of history, run on the as-of date of tests.risk_data (day 56).
The model is a stand-in with a fixed daily demand per item and a 10% lift on event days."""
from src import risk
from src.access import AccessConfig, add_user
from src.backtest import BacktestResult
from src.risk import run_risk
from tests.risk_data import CONFIG, day, make_store

ACCESS = AccessConfig("store-001", "deli")
PASSWORD = "correct horse battery"
AS_OF = day(56)


class Model:
    """Stands in for a trained model: `base` a day per item, 10% more on a day with a confirmed
    event (its own days and the day before, as the real categories are)."""
    version = "stub@2026-07-27"
    training_window = "2026-06-01..2026-07-26"
    inputs_description = "stub"
    event_codes = {"home_game:higher:moderate": 0, "before:home_game:higher:moderate": 1,
                   "severe_weather:lower:large": 2, "before:severe_weather:lower:large": 3}
    categories = {}

    def __init__(self, base, lift=1.10):
        self.base, self.lift = base, lift

    def predict(self, item_id, days, inputs, known_through=None):
        rows = []
        for the_day in days:
            p50 = self.base[item_id] * (self.lift if inputs.event_context_on(the_day, known_through)
                                        != "none" else 1.0)
            rows.append((p50 * 0.8, p50, p50 * 1.2))
        return rows


def use_model(monkeypatch, model):
    monkeypatch.setattr(risk, "ensure_backtest", lambda *a, **k: BacktestResult(
        as_of=AS_OF, cutoffs_scored=8, item_days=100, model_mae=1.0, baseline_mae=2.0,
        model_scaled_mae=0.5, baseline_scaled_mae=1.0, interval_coverage=0.8, chosen_source="model",
        reason="model MAE 1.0 vs baseline MAE 2.0"))
    monkeypatch.setattr(risk, "train_model", lambda inputs, cutoff, config: model)


def build_store(tmp_path):
    """Two items, a spare far-dated lot of ITM1, an open exception, and two accounts."""
    connection = make_store(tmp_path)
    with connection:
        connection.execute("INSERT INTO item VALUES ('ITM2', 'Roast beef', 'lb', 1)")
        connection.execute("INSERT INTO lot VALUES ('BASE2', 'ITM2', 100000, ?, NULL, 1)", (str(day(0)),))
        connection.execute("INSERT INTO lot VALUES ('T1', 'ITM2', 10, ?, ?, 1)",
                           (str(day(56)), str(day(60))))
        connection.execute("INSERT INTO lot VALUES ('S1B', 'ITM1', 20, ?, ?, 1)",
                           (str(day(56)), str(day(120))))
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM2', ?, 1.0, 1)",
                               [(str(day(n)),) for n in range(56)])
        connection.execute("INSERT INTO exception (type, record_ref, reason, created_at) "
                           "VALUES ('missing_expiration', 'L9', 'no expiration date', 'now')")
    add_user(connection, "maria", "Maria Lopez", PASSWORD, "manager", "store-001", "deli")
    add_user(connection, "sam", "Sam Reed", PASSWORD, "staff", "store-001", "deli")
    return connection


def confirm_event_in_store(connection, start, end=None, decided=55, kind="home_game",
                           direction="higher", magnitude="moderate", note_id="N1"):
    """Insert a note and a confirmed event candidate, decided on day `decided`."""
    connection.execute("INSERT INTO note VALUES (?, ?, 'Home game.', 1, 'interpreted', NULL, 'x')",
                       (note_id, str(day(decided))))
    connection.execute(
        "INSERT INTO event_candidate (note_id, event_type, start_date, end_date, direction, "
        "magnitude, rationale, status, decided_by, decided_at, interpreter_version, proposed_json) "
        "VALUES (?, ?, ?, ?, ?, ?, 'Big game.', 'confirmed', 'maria', ?, 'x', '{}')",
        (note_id, kind, str(day(start)), str(day(end or start)), direction, magnitude,
         f"{day(decided)}T09:00:00+00:00"))
    connection.commit()


def one(connection, sql, args=()):
    return connection.execute(sql, args).fetchone()


def add_calibration(connection):
    """Two calibrated weeks and one recurring pattern, written directly with known numbers.
    Week of day(42): Turkey projected 4.0, discarded 5.0 (the S5 numbers); Roast beef discarded 2.0
    with nothing projected. Week of day(49): nothing at all. Roast beef is a three-week pattern."""
    week1, week2 = str(day(42)), str(day(49))
    for week in (week1, week2):
        connection.execute("INSERT INTO calibration_week VALUES (?, 'now')", (week,))
    connection.execute("INSERT INTO calibration VALUES (?, 'ITM1', 4.0, 5.0, 1.0, 12.0, 0, 1, 1, 3, 'now')", (week1,))
    connection.execute("INSERT INTO calibration VALUES (?, 'ITM2', NULL, 2.0, NULL, 10.0, 1, 1, 0, 3, 'now')", (week1,))
    scans = []
    for n, (on, qty) in enumerate(((28, 1.5), (35, 2.0), (43, 2.0)), 1):
        scan = f"PAT{n}"
        connection.execute("INSERT INTO discard VALUES (?, 'ITM2', ?, ?, 1)", (scan, str(day(on)), qty))
        scans.append(scan)
    pattern = connection.execute(
        "INSERT INTO recurring_pattern (item_id, first_week, last_week, weeks, total_discarded, created_at) "
        "VALUES ('ITM2', ?, ?, 3, 5.5, 'now')", (str(day(28)), week1)).lastrowid
    connection.executemany("INSERT INTO pattern_discard VALUES (?, ?)", [(pattern, s) for s in scans])
    connection.commit()
    return scans
