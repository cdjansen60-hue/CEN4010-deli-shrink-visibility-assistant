"""Review dashboard (C7), read side: what the page shows, built from stored records only.

Nothing here writes, and nothing is recomputed from the forecast model: every number comes from a
row the run or a manager stored. Every number a person will read is a `Shown`, a value with its
tier, so the page cannot print a projected figure without saying it is projected (report FR-8,
NFR-6, K3). Observed values (what was received, when a lot expires) are tier 1; estimates,
forecasts, projections and flags are tier 2.

Compared with "last period": the previous run (or, on request, the run nearest a week earlier).
The page always says which run that is.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
from pathlib import Path
from dataclasses import dataclass, field

from src.effects import EVENT_LABELS
from src.interpreter import MOCK_VERSION, label as interpreter_label
from src.review import latest_run

TIER_OBSERVED = 1
TIER_PROJECTED = 2
TIER_NAMES = {TIER_OBSERVED: "recorded (tier 1)", TIER_PROJECTED: "projected (tier 2)"}
# Units sold by the piece. A quantity in one of these is shown as a whole number.
COUNT_UNITS = {"ct", "each", "ea", "count", "pc", "pcs", "piece", "pieces"}


def num_text(value, unit):
    """A quantity's number: whole for counts, one decimal for weights. Never '-0'."""
    if unit in COUNT_UNITS:
        whole = int(abs(value) + 0.5 + 1e-9)          # halves round up (and 2.4999999 is 2.5)
        return f"{-whole if value < 0 and whole else whole}"
    return f"{0.0 if abs(value) < 0.05 else value:.1f}"


def qty_text(value, unit):
    return f"{num_text(value, unit)} {unit}".strip()


def tolerance_for(unit):
    """How small a change in a projection has to be to count as no change: the amount that would
    show as zero in this unit."""
    return COUNT_CHANGE_TOLERANCE if unit in COUNT_UNITS else CHANGE_TOLERANCE


def signed_text(value, unit):
    sign = "-" if value < 0 and num_text(value, unit).lstrip("-") not in ("0", "0.0") else "+"
    return f"{sign}{num_text(abs(value), unit)} {unit}".strip()
CHANGE_TOLERANCE = 0.05          # a change in projected unsold smaller than this is "Unchanged"
COUNT_CHANGE_TOLERANCE = 0.5     # for a count (shown as a whole number), half a unit: it would show as 0
REASON_MAX_CHARS = 160
COMPARE_PREVIOUS, COMPARE_WEEK = "previous", "week"
ONE_DAY = dt.timedelta(days=1)


@dataclass(frozen=True)
class Shown:
    """A number as the page shows it: the value, its unit, and which tier it belongs to."""
    value: float | None
    unit: str
    tier: int

    @property
    def text(self):
        if self.value is None:
            return "n/a"
        if self.unit == "%":
            return f"{self.value:+.0f}%"
        if self.unit == "days":
            return f"{self.value:.0f} day" + ("" if round(self.value) == 1 else "s")
        return qty_text(self.value, self.unit)

    @property
    def tier_name(self):
        return TIER_NAMES[self.tier]


def observed(value, unit=""):
    return Shown(value, unit, TIER_OBSERVED)


def projected(value, unit=""):
    return Shown(value, unit, TIER_PROJECTED)


# ------------------------------------------------------------------ view models
@dataclass(frozen=True)
class RunHeader:
    run_id: int
    as_of: dt.date
    started_at: str
    forecast_source: str                 # "model" or "baseline"
    forecast_label: str
    forecast_reason: str
    previous_run_id: int | None
    previous_as_of: dt.date | None
    events_confirmed_since: tuple        # (label, dates text, by) for each event new since then


@dataclass(frozen=True)
class Chip:
    """An event or holiday that moves a lot's forecast, with the model's estimated effect."""
    label: str
    dates: str
    effect: Shown | None                 # None: the model learned nothing about it
    note: str


@dataclass(frozen=True)
class Change:
    kind: str                            # New, Worse, Better, Unchanged
    previous: Shown | None
    delta: Shown | None
    previous_as_of: dt.date | None


@dataclass(frozen=True)
class FlagRow:
    flag_id: int
    rank: int
    item_id: str
    item_description: str
    line_id: str
    days_to_expiration: Shown
    expiration_date: dt.date
    estimated_stock: Shown
    projected_unsold: Shown
    projected_low: Shown | None
    projected_high: Shown | None
    status: str                          # open, reviewed, dismissed, expired
    status_by: str | None
    status_at: str | None
    forecast_source: str
    reason: str
    change: Change | None                # None when there is no earlier run to compare with
    chips: tuple
    without_events_line: str | None
    dismissal_note: str | None


@dataclass(frozen=True)
class OverviewRow:
    """One lot with stock, flagged or not, for the landing page."""
    item_id: str
    item_description: str
    line_id: str
    expiration_date: dt.date | None
    days_to_expiration: Shown | None
    estimated_stock: Shown
    will_sell: Shown | None              # estimated stock less what is projected to be left
    unsold: Shown | None
    low: Shown | None
    high: Shown | None
    status: str                          # one line saying what the run could say about the lot
    flagged: bool
    flag_id: int | None
    flag_status: str | None
    change: Change | None


@dataclass(frozen=True)
class Overview:
    header: RunHeader
    rows: tuple
    lots: int
    flagged: int
    not_evaluated: int


@dataclass(frozen=True)
class ClearedFlag:
    item_id: str
    item_description: str
    line_id: str
    previous_projected: Shown
    why: str


@dataclass(frozen=True)
class FlagList:
    header: RunHeader
    rows: tuple
    cleared: tuple


@dataclass(frozen=True)
class LotRecord:
    line_id: str
    item_id: str
    item_description: str
    received_qty: Shown
    receipt_date: dt.date
    expiration_date: dt.date
    source_file: str


@dataclass(frozen=True)
class ForecastDay:
    day: dt.date
    baseline: Shown
    p10: Shown | None
    p50: Shown | None
    p90: Shown | None


@dataclass(frozen=True)
class DemandChange:
    now: Shown
    before: Shown
    change: Shown | None
    previous_as_of: dt.date
    same_source: bool


@dataclass(frozen=True)
class ForecastBasis:
    source: str
    reason: str
    model_version: str | None
    days: tuple
    expected_demand: Shown
    change: DemandChange | None


@dataclass(frozen=True)
class EventUsed:
    candidate_id: int
    label: str
    dates: str
    direction: str
    magnitude: str
    rationale: str
    decided_by: str
    decided_at: str
    effect: Shown | None
    note: str


@dataclass(frozen=True)
class ContextBasis:
    holidays: tuple                      # (date, name), tier 1
    events: tuple                        # EventUsed
    events_note: str
    chips: tuple


@dataclass(frozen=True)
class OtherLot:
    line_id: str
    expiration_date: dt.date | None
    received_qty: Shown
    estimated_stock: Shown | None        # only for a lot this run flagged


@dataclass(frozen=True)
class AllocationBasis:
    assumption: str
    this_lot_estimate: Shown
    other_lots: tuple


@dataclass(frozen=True)
class FlagBasis:
    row: FlagRow
    lot: LotRecord
    forecast: ForecastBasis
    context: ContextBasis
    allocation: AllocationBasis


@dataclass(frozen=True)
class CandidateView:
    candidate_id: int
    event_type: str
    label: str
    dates: str
    direction: str
    magnitude: str
    rationale: str
    status: str
    decided_by: str | None
    decided_at: str | None
    interpreter: str                     # what to show: "Mock interpreter" or the version
    is_mock: bool
    effect_text: str
    original: dict | None                # the interpreter's proposal, when a manager edited it


@dataclass(frozen=True)
class NoteView:
    note_id: str
    note_date: dt.date
    text: str
    status: str
    rationale: str | None
    interpreter: str | None
    is_mock: bool
    candidate: CandidateView | None


@dataclass(frozen=True)
class CalendarDay:
    """One cell of the month grid."""
    day: dt.date
    in_month: bool
    is_today: bool                       # the data's today: the latest run's as-of date
    confirmed: tuple                     # labels of confirmed or edited events covering the day
    waiting: tuple                       # labels of proposed events still waiting for a decision
    holidays: tuple


@dataclass(frozen=True)
class CalendarMonth:
    month_start: dt.date
    title: str                           # "November 2026"
    weeks: tuple                         # tuples of seven CalendarDay, Monday first
    today: dt.date | None


@dataclass(frozen=True)
class DayNote:
    note_id: str
    text: str
    status: str


@dataclass(frozen=True)
class DayDetail:
    day: dt.date
    holidays: tuple
    events: tuple                        # CandidateView, including rejected ones (marked as such)
    notes: tuple                         # DayNote written on this day


@dataclass(frozen=True)
class ExceptionView:
    exception_id: int
    type: str
    record_ref: str
    reason: str
    status: str
    created_at: str
    resolved_by: str | None
    resolved_at: str | None
    resolution_note: str | None


@dataclass(frozen=True)
class LogEntry:
    at: str
    who: str
    what: str                            # reviewed, dismissed, reopened, or an action's kind
    item_description: str
    line_id: str
    detail: str


# ------------------------------------------------------------------ helpers
def _date(text):
    return dt.date.fromisoformat(text) if text else None


def _dates_text(start, end):
    return str(start) if start == end else f"{start} to {end}"


def _plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _row(connection, sql, args=()):
    return connection.execute(sql, args).fetchone()


def reason_text(stock, unit, projected_value, threshold):
    """The one-line reason on a flag: one short sentence (NFR-2 allows two). The item, lot, days and
    range are in their own columns, so the reason says why this lot is on the list: the projected
    leftover is over its flag threshold."""
    return (f"Projected {qty_text(projected_value, unit)} of {qty_text(stock, unit)} unsold, "
            f"over the {qty_text(threshold, unit)} threshold.")


# ------------------------------------------------------------------ runs and comparison
def comparison_run(connection, run_id, mode=COMPARE_PREVIOUS):
    """(run id, as-of date) of the run to compare with, or None: the previous run, or the earlier
    run whose as-of date is nearest a week before this one."""
    current = _row(connection, "SELECT as_of FROM run WHERE id = ?", (run_id,))
    earlier = connection.execute("SELECT id, as_of FROM run WHERE id < ? ORDER BY id DESC",
                                 (run_id,)).fetchall()
    if current is None or not earlier:
        return None
    if mode == COMPARE_WEEK:
        target = _date(current[0]) - dt.timedelta(days=7)
        best = min(earlier, key=lambda run: (abs((_date(run[1]) - target).days), -run[0]))
        return best[0], _date(best[1])
    return earlier[0][0], _date(earlier[0][1])


def _effects(connection, run_id):
    return connection.execute(
        "SELECT kind, ref, label, start_date, end_date, effect_pct, items, note "
        "FROM forecast_effect WHERE run_id = ? ORDER BY start_date, kind", (run_id,)).fetchall()


def _events_by_id(connection, ids):
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    return {row[0]: row for row in connection.execute(
        f"SELECT id, event_type, start_date, end_date, direction, magnitude, rationale, "
        f"decided_by, decided_at FROM event_candidate WHERE id IN ({marks})", list(ids))}


def _event_label(event_type):
    return EVENT_LABELS.get(event_type, event_type)


def _effect_pct_for(effects, candidate_id):
    for kind, ref, _, _, _, pct, _, _ in effects:
        if kind == "event" and ref == str(candidate_id):
            return pct
    return None


def _ids(text):
    return [int(part) for part in text.split(",") if part]


def run_header(connection, run_id=None, compare=COMPARE_PREVIOUS):
    run = latest_run(connection)
    if run is None:
        return None
    run_id = run_id or run[0]
    row = _row(connection, "SELECT id, as_of, started_at, forecast_source, forecast_reason, "
                           "events_used FROM run WHERE id = ?", (run_id,))
    previous = comparison_run(connection, run_id, compare)
    since = []
    if previous:
        old_used = set(_ids(_row(connection, "SELECT events_used FROM run WHERE id = ?",
                                 (previous[0],))[0]))
        effects = _effects(connection, run_id)
        events = _events_by_id(connection, [i for i in _ids(row[5]) if i not in old_used])
        for candidate_id, event in sorted(events.items()):
            pct = _effect_pct_for(effects, candidate_id)
            text = _event_label(event[1]) + (f" {pct:+.0f}%" if pct is not None else "")
            since.append((text, _dates_text(event[2], event[3]), event[7]))
    source_label = ("Model forecast (projected, tier 2)" if row[3] == "model"
                    else "Baseline forecast (projected, tier 2): events and holidays are not used")
    return RunHeader(row[0], _date(row[1]), row[2], row[3], source_label, row[4],
                     previous[0] if previous else None, previous[1] if previous else None,
                     tuple(since))


# ------------------------------------------------------------------ flag status
def _lot_status(connection, line_id, flag_status, expiration, as_of):
    """(status, who, when, reason, projected at decision) for a lot, as of the latest run."""
    decision = _row(connection, "SELECT reviewer, decision, reason, projected_unsold, decided_at "
                                "FROM review WHERE line_id = ? ORDER BY id DESC LIMIT 1", (line_id,))
    status = "expired" if expiration < as_of else flag_status
    if decision and decision[1] != "reopened":
        return status, decision[0], decision[4], decision
    return status, None, None, decision


def describe_change(change):
    """One short phrase for the change column: 'Worse, +2.0 lb (was 4.0 lb)', 'New', and so on."""
    if change is None:
        return "no earlier run"
    if change.kind == "New":
        return "New"
    if change.kind == "Unchanged":
        return f"Unchanged ({change.previous.text})"
    return f"{change.kind}, {signed_text(change.delta.value, change.delta.unit)} (was {change.previous.text})"


def describe_chips(chips):
    """The events and holidays on a flag as one line: 'Home game +10%; Founders Day: no effect learned'."""
    return "; ".join(f"{chip.label} {chip.effect.text}" if chip.effect is not None
                     else f"{chip.label}: no effect learned" for chip in chips)


# ------------------------------------------------------------------ the flag list
def _chips_for(effects, as_of, expiration):
    """Events and holidays inside the lot's selling days (the as-of date to the day before it
    expires), each with the model's estimated effect."""
    last_day = expiration - ONE_DAY
    chips = []
    for kind, ref, name, start, end, pct, items, note in effects:
        start_date, end_date = _date(start), _date(end)
        if end_date < as_of or start_date > last_day:
            continue
        chips.append(Chip(name, _dates_text(start_date, end_date),
                          projected(pct, "%") if pct is not None else None, note))
    return tuple(chips)


def _change(now, previous_row, previous_as_of, unit):
    if previous_row is None:
        return Change("New", None, None, previous_as_of)
    before = previous_row[0]
    delta = now - before
    tolerance = tolerance_for(unit)
    kind = "Worse" if delta > tolerance else "Better" if delta < -tolerance else "Unchanged"
    return Change(kind, projected(before, unit), projected(delta, unit), previous_as_of)


def _flag_rows(connection, run_id, as_of, previous):
    effects = _effects(connection, run_id)
    previous_flags = {}
    if previous:
        previous_flags = {row[0]: row[1:] for row in connection.execute(
            "SELECT line_id, projected_unsold FROM flag WHERE run_id = ?", (previous[0],))}
    rows = []
    query = ("SELECT flag.id, flag.rank, lot.item_id, item.description, flag.line_id, "
             "flag.days_to_expiration, lot.expiration_date, flag.estimated_stock, "
             "flag.projected_unsold, flag.projected_unsold_low, flag.projected_unsold_high, "
             "flag.projected_unsold_no_events, flag.status, flag.forecast_source, "
             "lot.received_qty, item.selling_unit, flag.threshold "
             "FROM flag JOIN lot ON lot.line_id = flag.line_id JOIN item ON item.item_id = lot.item_id "
             "WHERE flag.run_id = ? ORDER BY flag.rank")
    for (flag_id, rank, item_id, description, line_id, days, expiration, stock, unsold, low, high,
         no_events, flag_status, source, received, unit, threshold) in connection.execute(query,
                                                                                         (run_id,)):
        expiration_date = _date(expiration)
        status, who, when, decision = _lot_status(connection, line_id, flag_status,
                                                  expiration_date, as_of)
        change = _change(unsold, previous_flags.get(line_id), previous[1], unit) if previous else None
        note = None
        if status == "dismissed" and decision and abs(unsold - decision[3]) > tolerance_for(unit):
            note = (f"Dismissed at {qty_text(decision[3], unit)} projected unsold; "
                    f"now {qty_text(unsold, unit)}.")
        line = None
        if no_events is not None and abs(no_events - unsold) > tolerance_for(unit):
            line = (f"Without confirmed events this lot would project {qty_text(no_events, unit)} "
                    f"unsold; with them {qty_text(unsold, unit)}.")
        rows.append(FlagRow(
            flag_id, rank, item_id, description, line_id, observed(days, "days"), expiration_date,
            projected(stock, unit), projected(unsold, unit),
            projected(low, unit) if low is not None else None,
            projected(high, unit) if high is not None else None,
            status, who, when, source,
            reason_text(stock, unit, unsold, threshold),
            change, _chips_for(effects, as_of, expiration_date), line, note))
    return tuple(rows)


def _cleared(connection, run_id, as_of, previous):
    """Lots flagged in the previous run and not in this one, with a reason only where stored data
    supports one."""
    if not previous:
        return ()
    now_lots = {row[0] for row in connection.execute("SELECT line_id FROM flag WHERE run_id = ?",
                                                     (run_id,))}
    effects = _effects(connection, run_id)
    new_ids = [i for i in _ids(_row(connection, "SELECT events_used FROM run WHERE id = ?",
                                    (run_id,))[0])
               if i not in set(_ids(_row(connection, "SELECT events_used FROM run WHERE id = ?",
                                         (previous[0],))[0]))]
    new_events = _events_by_id(connection, new_ids)
    cleared = []
    query = ("SELECT flag.line_id, lot.item_id, item.description, lot.expiration_date, "
             "flag.projected_unsold, item.selling_unit FROM flag "
             "JOIN lot ON lot.line_id = flag.line_id JOIN item ON item.item_id = lot.item_id "
             "WHERE flag.run_id = ? ORDER BY flag.rank")
    for line_id, item_id, description, expiration, was, unit in connection.execute(query,
                                                                                    (previous[0],)):
        if line_id in now_lots:
            continue
        expiration_date = _date(expiration)
        if expiration_date <= as_of:
            why = "The lot has expired."
        else:
            overlapping = [event for event in new_events.values()
                           if _date(event[3]) >= as_of and _date(event[2]) < expiration_date]
            if overlapping:
                event = overlapping[0]
                pct = _effect_pct_for(effects, event[0])
                why = (f"{_event_label(event[1])}, {_dates_text(event[2], event[3])}"
                       + (f" ({pct:+.0f}%)" if pct is not None else "")
                       + f", was confirmed since the previous run.")
            else:
                why = ("No longer flagged: below the threshold now, or the item's data checks "
                       "suppress it.")
        cleared.append(ClearedFlag(item_id, description, line_id, projected(was, unit), why))
    return tuple(cleared)


def flag_list(connection, compare=COMPARE_PREVIOUS, statuses=None):
    """The ranked flags of the latest run with each one's change since the comparison run, and the
    flags that cleared since then. `statuses` filters the rows (all of them if None)."""
    header = run_header(connection, None, compare)
    if header is None:
        return None
    previous = (header.previous_run_id, header.previous_as_of) if header.previous_run_id else None
    rows = _flag_rows(connection, header.run_id, header.as_of, previous)
    if statuses is not None:
        rows = tuple(row for row in rows if row.status in statuses)
    return FlagList(header, rows, _cleared(connection, header.run_id, header.as_of, previous))


# ------------------------------------------------------------------ the overview of every lot
NOT_PROJECTED = {
    "beyond_horizon": "Not evaluated: beyond forecast window",
    "no_expiration": "Not evaluated: no expiration date",
    "no_forecast": "Not evaluated: too little sales history",
}


def _overview_status(status, flagged, rank, flag_status, threshold, unit):
    if status == "projected":
        if not flagged:
            return f"OK: under its flag threshold of {qty_text(threshold, unit)}"
        text = f"Flagged (priority {rank})"
        return text if flag_status in (None, "open") else f"{text}, {flag_status}"
    if status == "suppressed":
        return "Not flagged: sales data missing"
    return NOT_PROJECTED[status]


def overview(connection, compare=COMPARE_PREVIOUS):
    """Every lot with stock in the latest run, soonest expiration first, with what the run
    projected for it (flagged or not), how that changed since the comparison run, and why a lot
    has no projection when it has none."""
    header = run_header(connection, None, compare)
    if header is None:
        return None
    previous = {}
    if header.previous_run_id:
        previous = {row[0]: row[1] for row in connection.execute(
            "SELECT line_id, projected_unsold FROM lot_projection "
            "WHERE run_id = ? AND projected_unsold IS NOT NULL", (header.previous_run_id,))}
    rows = []
    query = ("SELECT lp.item_id, item.description, lp.line_id, lp.expiration_date, "
             "lp.days_to_expiration, lp.estimated_stock, lp.projected_unsold, lp.projected_unsold_low, "
             "lp.projected_unsold_high, lp.status, lp.flagged, item.selling_unit, flag.id, "
             "flag.rank, flag.status, lp.threshold FROM lot_projection lp "
             "JOIN item ON item.item_id = lp.item_id "
             "LEFT JOIN flag ON flag.run_id = lp.run_id AND flag.line_id = lp.line_id "
             "WHERE lp.run_id = ? ORDER BY lp.days_to_expiration IS NULL, lp.days_to_expiration, "
             "item.description, lp.line_id")
    for (item_id, description, line_id, expiration, days, stock, unsold, low, high, status, flagged,
         unit, flag_id, rank, flag_status, threshold) in connection.execute(query,
                                                                            (header.run_id,)):
        change = None
        if header.previous_run_id and unsold is not None:
            change = _change(unsold, (previous[line_id],) if line_id in previous else None,
                             header.previous_as_of, unit)
        rows.append(OverviewRow(
            item_id, description, line_id, _date(expiration),
            observed(days, "days") if days is not None else None,
            projected(stock, unit),
            projected(max(stock - unsold, 0.0), unit) if unsold is not None else None,
            projected(unsold, unit) if unsold is not None else None,
            projected(low, unit) if low is not None else None,
            projected(high, unit) if high is not None else None,
            _overview_status(status, bool(flagged), rank, flag_status, threshold, unit),
            bool(flagged), flag_id,
            flag_status, change))
    return Overview(header, tuple(rows), len(rows), sum(row.flagged for row in rows),
                    sum(row.unsold is None for row in rows))


# ------------------------------------------------------------------ a flag's basis (FR-7, E13)
def _forecast_days(connection, run_id, item_id, as_of, expiration, unit):
    days = []
    for day, baseline, p10, p50, p90, version in connection.execute(
            "SELECT forecast_date, baseline_qty, p10_qty, p50_qty, p90_qty, model_version "
            "FROM forecast WHERE run_id = ? AND item_id = ? AND forecast_date >= ? "
            "AND forecast_date < ? ORDER BY forecast_date",
            (run_id, item_id, as_of.isoformat(), expiration.isoformat())):
        days.append((ForecastDay(_date(day), projected(baseline, unit),
                                 projected(p10, unit) if p10 is not None else None,
                                 projected(p50, unit) if p50 is not None else None,
                                 projected(p90, unit) if p90 is not None else None), version))
    return days


def _used(day):
    return day.p50.value if day.p50 is not None else day.baseline.value


def flag_basis(connection, flag_id, compare=COMPARE_PREVIOUS):
    """The four things behind a flag, each from a stored record: the lot, the forecast with its
    interval, the context signals used, and the stock-allocation assumption."""
    flag = _row(connection, "SELECT run_id, line_id FROM flag WHERE id = ?", (flag_id,))
    if flag is None:
        return None
    run_id, line_id = flag
    header = run_header(connection, run_id, compare)
    previous = (header.previous_run_id, header.previous_as_of) if header.previous_run_id else None
    row = next(r for r in _flag_rows(connection, run_id, header.as_of, previous)
               if r.flag_id == flag_id)
    lot_row = _row(connection, "SELECT lot.item_id, item.description, item.selling_unit, "
                               "lot.received_qty, lot.receipt_date, lot.expiration_date, "
                               "source_file.path FROM lot JOIN item ON item.item_id = lot.item_id "
                               "JOIN source_file ON source_file.id = lot.source_file_id "
                               "WHERE lot.line_id = ?", (line_id,))
    item_id, description, unit, received, receipt, expiration, path = lot_row
    expiration_date = _date(expiration)
    lot = LotRecord(line_id, item_id, description, observed(received, unit), _date(receipt),
                    expiration_date, Path(path).name)      # the file, not the folder it was in

    run_row = _row(connection, "SELECT forecast_source, forecast_reason, model_version "
                               "FROM run WHERE id = ?", (run_id,))
    pairs = _forecast_days(connection, run_id, item_id, header.as_of, expiration_date, unit)
    days = tuple(day for day, _ in pairs)
    total = projected(sum(_used(day) for day in days), unit)
    change = None
    if previous:
        before = {day.day: day for day, _ in _forecast_days(
            connection, previous[0], item_id, header.as_of, expiration_date, unit)}
        common = [day for day in days if day.day in before]
        if common:
            now_sum = sum(_used(day) for day in common)
            old_sum = sum(_used(before[day.day]) for day in common)
            same = all((day.p50 is None) == (before[day.day].p50 is None) for day in common)
            pct = (now_sum / old_sum - 1) * 100 if old_sum > 1e-9 else None
            change = DemandChange(projected(now_sum, unit), projected(old_sum, unit),
                                  projected(pct, "%") if pct is not None else None,
                                  previous[1], same)
    forecast = ForecastBasis(run_row[0], run_row[1], run_row[2], days, total, change)

    holidays = tuple((_date(day), value) for day, value in connection.execute(
        "SELECT signal_date, value FROM context_signal WHERE type = 'holiday' "
        "AND signal_date >= ? AND signal_date < ? ORDER BY signal_date",
        (header.as_of.isoformat(), expiration_date.isoformat())))
    effects = _effects(connection, run_id)
    chips = _chips_for(effects, header.as_of, expiration_date)
    events, note = [], ""
    if run_row[0] == "model":
        ids = [int(ref) for kind, ref, *_ in effects if kind == "event"]
        for candidate_id, event in sorted(_events_by_id(connection, ids).items()):
            if _date(event[3]) < header.as_of or _date(event[2]) - ONE_DAY >= expiration_date:
                continue
            events.append(EventUsed(candidate_id, _event_label(event[1]),
                                    _dates_text(event[2], event[3]), event[4], event[5], event[6],
                                    event[7], event[8],
                                    (lambda pct: projected(pct, "%") if pct is not None else None)(
                                        _effect_pct_for(effects, candidate_id)), ""))
        note = "" if events else "No confirmed event falls inside this lot's selling days."
    else:
        note = "Baseline forecast: confirmed events and holidays are not used for this flag."
    context = ContextBasis(holidays, tuple(events), note, chips)

    assumption = _row(connection, "SELECT allocation_assumption FROM flag WHERE id = ?",
                      (flag_id,))[0]
    flagged = {r[0]: r[1] for r in connection.execute(
        "SELECT line_id, estimated_stock FROM flag WHERE run_id = ?", (run_id,))}
    others = tuple(
        OtherLot(other, _date(exp), observed(qty, unit),
                 projected(flagged[other], unit) if other in flagged else None)
        for other, exp, qty in connection.execute(
            "SELECT line_id, expiration_date, received_qty FROM lot WHERE item_id = ? "
            "AND line_id != ? AND receipt_date <= ? AND (expiration_date IS NULL OR expiration_date >= ?) "
            "ORDER BY expiration_date IS NULL, expiration_date", (item_id, line_id,
                                                                 header.as_of.isoformat(),
                                                                 header.as_of.isoformat())))
    allocation = AllocationBasis(assumption, row.estimated_stock, others)
    return FlagBasis(row, lot, forecast, context, allocation)


# ------------------------------------------------------------------ notes and events
def _candidate_view(connection, candidate, effects, run_source):
    (candidate_id, event_type, start, end, direction, magnitude, rationale, status, by, at,
     version, proposed_json) = candidate
    pct = _effect_pct_for(effects, candidate_id)
    if status in ("proposed", "rejected"):
        effect_text = "Not in the forecast." if status == "rejected" else \
            "Not in the forecast until you confirm it."
    elif run_source == "baseline":
        effect_text = "Baseline forecast: events are not used."
    elif any(kind in ("event", "event_before") and ref == str(candidate_id) and p is None
             for kind, ref, _, _, _, p, _, _ in effects):
        effect_text = "No effect learned: too little history, so these days are forecast as ordinary days."
    elif pct is not None:
        effect_text = f"The model's estimate: {pct:+.0f}% on these days (projected, tier 2)."
    else:
        effect_text = "Takes effect at the next refresh."
    original = None
    if status == "edited":
        original = json.loads(proposed_json)
    return CandidateView(candidate_id, event_type, _event_label(event_type), _dates_text(start, end), direction,
                         magnitude, rationale, status, by, at, interpreter_label(version),
                         version == MOCK_VERSION, effect_text, original)


def notes_view(connection):
    """Notes, newest first, each with its candidate. Undecided candidates come first."""
    run = latest_run(connection)
    effects, source = ([], None)
    if run:
        effects = _effects(connection, run[0])
        source = _row(connection, "SELECT forecast_source FROM run WHERE id = ?", (run[0],))[0]
    by_note = {}
    for row in connection.execute(
            "SELECT id, event_type, start_date, end_date, direction, magnitude, rationale, status, "
            "decided_by, decided_at, interpreter_version, proposed_json, note_id "
            "FROM event_candidate"):
        by_note[row[12]] = row[:12]
    views = []
    for note_id, note_date, text, status, rationale, version in connection.execute(
            "SELECT note_id, note_date, note_text, status, rationale, interpreter_version FROM note "
            "ORDER BY note_date DESC, note_id DESC"):
        candidate = (_candidate_view(connection, by_note[note_id], effects, source)
                     if note_id in by_note else None)
        views.append(NoteView(note_id, _date(note_date), text, status, rationale,
                              interpreter_label(version) if version else None,
                              bool(version and version == MOCK_VERSION), candidate))
    views.sort(key=lambda note: 0 if note.candidate and note.candidate.status == "proposed" else 1)
    return tuple(views)


# ------------------------------------------------------------------ the calendar
def calendar_month(connection, year, month):
    """The month as a grid of weeks (Monday first) with, for each day, the confirmed events, the
    events waiting for a manager, and the holidays that fall on it. A rejected event is not shown,
    since it changes nothing."""
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(year, month)
    first, last = weeks[0][0], weeks[-1][-1]
    run = latest_run(connection)
    by_day = {}
    for event_type, start, end, status in connection.execute(
            "SELECT event_type, start_date, end_date, status FROM event_candidate "
            "WHERE status != 'rejected' AND end_date >= ? AND start_date <= ? ORDER BY id",
            (first.isoformat(), last.isoformat())):
        day, stop = max(_date(start), first), min(_date(end), last)
        while day <= stop:
            slot = by_day.setdefault(day, ([], []))
            slot[1 if status == "proposed" else 0].append(_event_label(event_type))
            day += ONE_DAY
    holidays = {}
    for signal_date, value in connection.execute(
            "SELECT signal_date, value FROM context_signal WHERE type = 'holiday' "
            "AND signal_date BETWEEN ? AND ? ORDER BY signal_date, value",
            (first.isoformat(), last.isoformat())):
        holidays.setdefault(_date(signal_date), []).append(value)
    today = run[1] if run else None
    grid = tuple(tuple(
        CalendarDay(day, day.month == month, day == today,
                    tuple(by_day.get(day, ([], []))[0]), tuple(by_day.get(day, ([], []))[1]),
                    tuple(holidays.get(day, ())))
        for day in week) for week in weeks)
    return CalendarMonth(dt.date(year, month, 1), f"{calendar.month_name[month]} {year}", grid, today)


def day_detail(connection, day):
    """Everything known about one day: the events covering it (with their status and, for a
    confirmed one, the model's estimated effect from the latest run), its holidays, and the notes
    written on it."""
    effects, source = [], None
    run = latest_run(connection)
    if run:
        effects = _effects(connection, run[0])
        source = _row(connection, "SELECT forecast_source FROM run WHERE id = ?", (run[0],))[0]
    events = tuple(_candidate_view(connection, row, effects, source) for row in connection.execute(
        "SELECT id, event_type, start_date, end_date, direction, magnitude, rationale, status, "
        "decided_by, decided_at, interpreter_version, proposed_json FROM event_candidate "
        "WHERE start_date <= ? AND end_date >= ? ORDER BY id", (day.isoformat(), day.isoformat())))
    holidays = tuple(value for (value,) in connection.execute(
        "SELECT value FROM context_signal WHERE type = 'holiday' AND signal_date = ? ORDER BY value",
        (day.isoformat(),)))
    notes = tuple(DayNote(*row) for row in connection.execute(
        "SELECT note_id, note_text, status FROM note WHERE note_date = ? ORDER BY note_id",
        (day.isoformat(),)))
    return DayDetail(day, holidays, events, notes)


# ------------------------------------------------------------------ weekly calibration (C6, FR-10, E8)
@dataclass(frozen=True)
class CalibrationRow:
    item_id: str
    item_description: str
    lots_expired: int
    lots_projected: int
    projected: Shown | None              # tier 2: what the system expected to be left
    discarded: Shown                     # tier 1: what was scanned as discarded
    variance: Shown | None               # tier 2: discarded minus projected
    over: bool                           # over the weekly discard threshold


@dataclass(frozen=True)
class CalibrationWeek:
    week_start: dt.date
    week_end: dt.date
    rows: tuple
    totals: tuple                        # (unit, projected Shown or None, discarded Shown), per unit


@dataclass(frozen=True)
class PatternScan:
    scan_id: str
    discard_date: dt.date
    qty: Shown


@dataclass(frozen=True)
class PatternView:
    item_id: str
    item_description: str
    first_week: dt.date
    last_day: dt.date
    weeks: int
    total_discarded: Shown
    scans: tuple


@dataclass(frozen=True)
class CalibrationReport:
    weeks: tuple                         # newest first
    patterns: tuple
    lead_days: int | None


def calibration_report(connection):
    """The stored weekly calibration, newest week first, and the recurring patterns with the scans
    behind them. Item level only: no discard is tied to a lot."""
    units = dict(connection.execute("SELECT item_id, selling_unit FROM item"))
    names = dict(connection.execute("SELECT item_id, description FROM item"))
    by_week = {}
    lead = None
    for (week, item_id, projected_qty, discarded_qty, variance, over, lots_expired, lots_projected,
         lead_days) in connection.execute(
            "SELECT week_start, item_id, projected_qty, discarded_qty, variance, over, lots_expired, "
            "lots_projected, lead_days FROM calibration ORDER BY item_id"):     # grouped by week below
        unit = units[item_id]
        lead = lead_days
        by_week.setdefault(week, []).append(CalibrationRow(
            item_id, names[item_id], lots_expired, lots_projected,
            projected(projected_qty, unit) if projected_qty is not None else None,
            observed(discarded_qty, unit),
            projected(variance, unit) if variance is not None else None, bool(over)))
    weeks = []
    for (week,) in connection.execute("SELECT week_start FROM calibration_week ORDER BY week_start DESC"):
        rows = tuple(by_week.get(week, ()))
        totals = []
        for unit in sorted({units[row.item_id] for row in rows}):
            of_unit = [row for row in rows if units[row.item_id] == unit]
            counted = [row.projected.value for row in of_unit if row.projected is not None]
            totals.append((unit, projected(sum(counted), unit) if counted else None,
                           observed(sum(row.discarded.value for row in of_unit), unit)))
        start = _date(week)
        weeks.append(CalibrationWeek(start, start + dt.timedelta(days=6), rows, tuple(totals)))
    patterns = []
    for pattern_id, item_id, first_week, last_week, count, total in connection.execute(
            "SELECT id, item_id, first_week, last_week, weeks, total_discarded FROM recurring_pattern "
            "ORDER BY last_week DESC, item_id"):
        unit = units[item_id]
        scans = tuple(PatternScan(scan_id, _date(on), observed(qty, unit)) for scan_id, on, qty in connection.execute(
            "SELECT discard.scan_id, discard.discard_date, discard.qty FROM pattern_discard "
            "JOIN discard ON discard.scan_id = pattern_discard.scan_id WHERE pattern_id = ? "
            "ORDER BY discard.discard_date, discard.scan_id", (pattern_id,)))
        patterns.append(PatternView(item_id, names[item_id], _date(first_week),
                                    _date(last_week) + dt.timedelta(days=6), count,
                                    observed(total, unit), scans))
    return CalibrationReport(tuple(weeks), tuple(patterns), lead)


# ------------------------------------------------------------------ is the page current? (NFR-7, E9)
STAGE_WORDS = {"ingest": "ingest", "interpret": "interpret notes", "forecast_risk": "forecast and risk",
               "calibrate": "weekly calibration"}
ORIGIN_WORDS = {"daily": "daily run", "refresh": "refresh", "demo": "run"}


@dataclass(frozen=True)
class PageState:
    stale: bool                          # the results shown are not current
    message: str
    attempted_at: str                    # when the latest pipeline run started (UTC text)
    last_run_id: int | None              # the results shown, if any
    last_as_of: dt.date | None
    age: str | None                      # how long ago those results were made, in words


def age_words(started_at, now):
    seconds = (now - dt.datetime.fromisoformat(started_at)).total_seconds()   # negative reads as < 1 min
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {word}" + ("" if count == 1 else "s")
    return "less than a minute"


def page_state(connection, now=None):
    """None when the latest pipeline run succeeded (or none was logged). Otherwise what the page
    must say: stale results after a failed run or a run with no new data, or, when only the weekly
    calibration failed, a note that the flags are current but the report was not updated."""
    latest = connection.execute(
        "SELECT origin, started_at, status, failed_stage, reason FROM pipeline_run "
        "WHERE status != 'running' ORDER BY id DESC LIMIT 1").fetchone()
    if latest is None:
        return None
    origin, attempted, status, failed_stage, reason = latest
    when = attempted[:16].replace("T", " ") + " UTC"
    if status == "ok":
        if failed_stage != "calibrate":
            return None
        return PageState(False, f"The flags are current, but the weekly calibration could not be updated "
                                f"in the latest {ORIGIN_WORDS.get(origin, 'run')} ({when}): {reason}. "
                                "The Reports tab shows the weeks calibrated before it.", attempted,
                         None, None, None)
    now = now or dt.datetime.now(dt.timezone.utc)
    good = connection.execute("SELECT id, as_of, started_at FROM run ORDER BY id DESC LIMIT 1").fetchone()
    what = (f"failed at {STAGE_WORDS.get(failed_stage, failed_stage)}: {reason}" if status == "failed"
            else "found no new sales data")
    head = f"These results are not current. The latest {ORIGIN_WORDS.get(origin, 'run')} ({when}) {what}."
    if good is None:
        return PageState(True, head + " There are no earlier results to show.", attempted, None, None, None)
    age = age_words(good[2], now)
    return PageState(True, f"{head} Showing run {good[0]}, data as of {good[1]}, made {age} ago.",
                     attempted, good[0], _date(good[1]), age)


# ------------------------------------------------------------------ exceptions and the log
def exceptions_view(connection, status="open"):
    query = ("SELECT id, type, record_ref, reason, status, created_at, resolved_by, resolved_at, "
             "resolution_note FROM exception")
    args = ()
    if status:
        query += " WHERE status = ?"
        args = (status,)
    return tuple(ExceptionView(*row) for row in connection.execute(query + " ORDER BY id DESC", args))


def action_log(connection, limit=200):
    """Reviews and recorded actions, newest first (K5)."""
    entries = []
    for at, who, decision, line_id, description, reason in connection.execute(
            "SELECT review.decided_at, review.reviewer, review.decision, review.line_id, "
            "item.description, review.reason FROM review JOIN lot ON lot.line_id = review.line_id "
            "JOIN item ON item.item_id = lot.item_id"):
        entries.append(LogEntry(at, who, decision, description, line_id, reason))
    for at, who, kind, line_id, description, detail in connection.execute(
            "SELECT flag_action.recorded_at, flag_action.recorded_by, flag_action.kind, "
            "flag_action.line_id, item.description, flag_action.detail FROM flag_action "
            "JOIN lot ON lot.line_id = flag_action.line_id JOIN item ON item.item_id = lot.item_id"):
        entries.append(LogEntry(at, who, kind.replace("_", " "), description, line_id, detail))
    entries.sort(key=lambda entry: entry.at, reverse=True)
    return tuple(entries[:limit])


# ------------------------------------------------------------------ for the tier-label check (E14)
def numbers_without_a_tier(view):
    """Walk a view model and return the paths of numbers that are not wrapped in a Shown. Ids,
    ranks and counts are the only plain numbers a view may hold."""
    allowed = {"flag_id", "rank", "run_id", "previous_run_id", "candidate_id", "exception_id",
               "items", "lots", "flagged", "not_evaluated", "lots_expired", "lots_projected", "weeks",
               "lead_days"}
    problems = []

    def walk(value, path):
        if isinstance(value, Shown):
            return
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            if path.split(".")[-1].split("[")[0] not in allowed:
                problems.append(path)
        elif isinstance(value, (list, tuple)):
            for index, part in enumerate(value):
                walk(part, f"{path}[{index}]")
        elif hasattr(value, "__dataclass_fields__"):
            for name in value.__dataclass_fields__:
                walk(getattr(value, name), f"{path}.{name}" if path else name)
        elif isinstance(value, dict):
            for key, part in value.items():
                walk(part, f"{path}.{key}")

    walk(view, "")
    return problems
