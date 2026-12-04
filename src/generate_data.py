"""Synthetic data generator (build step 1).

Writes CSV feeds (items, receiving, sales, discards, notes) plus a truth/ folder
that the pipeline never reads. Parameter values come from
docs/synthetic-data-spec.md and are starting values to tune against the backtest.

Quantities are held as whole "steps" internally (0.25 lb or 1 count) so
rounding to the selling unit never produces float drift.

Usage:
    python -m src.generate_data --items 40 --weeks 26 --seed 42 --out data/generated
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import holidays
import numpy as np
import yaml

# ---------------------------------------------------------------- spec values
# Numeric parameters live in data/generator_config.yaml (explained there). They are
# read once at import, so changing the file changes the generated data.
CONFIG_PATH = Path(__file__).resolve().parent.parent / "data" / "generator_config.yaml"
with open(CONFIG_PATH, encoding="utf-8") as config_file:
    _config = yaml.safe_load(config_file)

WEEKDAY = _config["weekday"]                     # Mon..Sun
NOISE_RANGE = _config["noise_range"]
SHELF_SHORT = _config["shelf_short"]             # days
SHELF_LONG = _config["shelf_long"]               # days
SHORT_SHELF_SHARE = _config["short_shelf_share"]
DELIVERY_GAP = _config["delivery_gap"]           # days between deliveries
DELIVERY_SIZE = _config["delivery_size"]         # x base demand x min(gap, shelf)
STEP = _config["step"]
HOLIDAY_LIFT = _config["holiday_lift"]
HOLIDAY_DIP_AFTER = _config["holiday_dip_after"]
PRE_HOLIDAY_RAMP = _config["pre_holiday_ramp"]
DIP = _config["dip"]
# type: (multiplier, also applies the day before)
EVENT_EFFECT = {event_type: (effect["multiplier"], effect["also_day_before"])
                for event_type, effect in _config["event_effect"].items()}
EVENT_COUNTS = _config["event_counts"]
N_NON_EVENT = _config["n_non_event_notes"]
N_AMBIGUOUS = _config["n_ambiguous_notes"]
DEFECT_COUNT = _config["defect_count"]           # inclusive, per defect type
DAMAGE_RATE = _config["damage_rate"]             # chance per item-day of a random extra discard

S3_NOTE = "high school playoff game Friday night."

POOL = (
    [(n, "lb") for n in (
        "Sliced ham", "Oven roasted chicken breast", "Genoa salami", "Provolone cheese",
        "Swiss cheese", "American cheese", "Sharp cheddar", "Pastrami", "Corned beef",
        "Bologna", "Honey ham", "Smoked turkey", "Roast turkey", "Pepper jack cheese",
        "Potato salad", "Coleslaw", "Chicken salad", "Tuna salad", "Egg salad",
        "Pasta salad", "Three bean salad", "Cucumber salad", "Hummus", "Pimento cheese",
        "Baked beans", "Mashed potatoes")]
    + [(n, "ct") for n in (
        "Rotisserie chicken", "Turkey sandwich", "Italian sandwich",
        "Ham and cheese sandwich", "Chicken Caesar wrap", "Veggie wrap",
        "Party tray cold cuts", "Mac and cheese cup", "Chicken noodle soup cup",
        "Tomato soup cup", "Cheese pizza slice", "Fried chicken tenders box",
        "Egg roll", "Deviled eggs tray")]
)

NOTE_TEMPLATES = {
    "home_game": [
        "Home football game {day} night, expect a crowd.",
        "Homecoming game this {day}.",
        "Local team has a big home game {day}.",
        "Basketball regional at the high school on {day}."],
    "festival": [
        "Town food festival downtown on {day}.",
        "Street fair {day} near the store.",
        "Community festival at the park {day}, lots of foot traffic.",
        "Farmers market and festival {day}."],
    "severe_weather": [
        "Storm forecast for {day}, local advisory out.",
        "Heavy rain and wind expected {day}.",
        "Ice warning {day}, roads closed.",
        "Tropical storm watch, expecting a slow {day}."],
    "promotion": [
        "Deli promo on sliced meats {day}.",
        "Sale on party trays {day}.",
        "Store promotion {day}: buy one get one on salads.",
        "Ad flyer runs {day}, deli items featured."],
}
NON_EVENT_NOTES = [
    "Slicer was cleaned and serviced.", "Delivery truck arrived late.",
    "New hire starts Monday.", "Case lights replaced.",
    "Reminder: update labels on prepared foods.", "Health inspection passed last week.",
    "Ran out of gloves this morning.", "Back door sticky, maintenance called.",
    "Switched cheese supplier, same price.", "Break room fridge is broken."]
AMBIGUOUS_NOTES = [
    "Might be a game this weekend, not sure.", "Heard it could rain Thursday, maybe.",
    "Someone said there's a fair next month sometime.",
    "Corporate may run a promo, no dates yet.", "Big crowd last Saturday, not sure why."]


# ------------------------------------------------------------------ structures
@dataclass
class Item:
    item_id: str
    name: str
    unit: str
    base: float        # expected steps per day before multipliers
    weekday_skew: float  # 0 = flat across the week, 1 = full WEEKDAY pattern, 1.5 = exaggerated
    shelf: int
    noise: float
    first_day: dt.date
    anchor: str | None = None

    @property
    def step(self) -> float:
        return STEP[self.unit]


def qty_str(item_unit: str, steps: int) -> str:
    return format(steps * STEP[item_unit], "g")


# --------------------------------------------------------------------- setup
def make_items(rng, n_items, start, end, weeks):
    items = []
    order = rng.permutation(len(POOL))
    n_weekend, n_flat = round(0.25 * n_items), round(0.25 * n_items)
    skews = [1.5] * n_weekend + [0.0] * n_flat + [1.0] * (n_items - n_weekend - n_flat)
    skews = [skews[i] for i in rng.permutation(n_items)]
    short_hist = {}
    if n_items >= 10 and weeks >= 8:
        picks = rng.choice(n_items, 4, replace=False)
        short_hist = {int(picks[0]): 3, int(picks[1]): 3, int(picks[2]): 6, int(picks[3]): 6}
    for i in range(n_items):
        name, unit = POOL[order[i]] if i < len(POOL) else (
            f"Deli item {i + 1:03d}", ["lb", "ct"][int(rng.integers(0, 2))])
        low, high = (3, 14) if unit == "lb" else (8, 36)
        shelf = int(rng.integers(SHELF_SHORT[0], SHELF_SHORT[1] + 1)) if rng.random() < SHORT_SHELF_SHARE \
            else int(rng.integers(SHELF_LONG[0], SHELF_LONG[1] + 1))
        first = start
        if i in short_hist:
            first = end - dt.timedelta(days=short_hist[i] * 7 - 1)
        items.append(Item(f"ITM{i + 1:03d}", name, unit, rng.uniform(low, high) / STEP[unit],
                          skews[i], shelf, rng.uniform(*NOISE_RANGE), first))
    # Scenario anchors S1 to S3: hand-placed cases for E3, so the right answer can be
    # worked out on paper. Demand is stated in lb/day (base = lb / 0.25 lb per step).
    #   S1: one lot, 12 lb expiring as_of+5 at 1.6 lb/day, so about 4 lb projected unsold.
    #   S2: two lots (A 6 lb expiring as_of+2, B 8 lb expiring as_of+6) at 2 lb/day.
    #       Oldest-first sales leave about 2 lb of A unsold and B about even.
    #   S3: one 9 lb lot expiring the Sunday after the playoff game note (event path).
    # Their regular deliveries stop early (see simulate_item), so the lots below are
    # their only open stock. S3's 1.5 lb/day demand is my choice, not in the spec.
    items += [
        Item("S1", "Sliced turkey breast", "lb", 1.6 / 0.25, 0.0, 5, 0.12, start, "S1"),
        Item("S2", "Sliced roast beef", "lb", 2.0 / 0.25, 0.0, 6, 0.12, start, "S2"),
        Item("S3", "Macaroni salad", "lb", 1.5 / 0.25, 1.0, 5, 0.12, start, "S3"),
    ]
    return items


def holiday_factors(start, end):
    us_holidays = holidays.US(years=range(start.year, end.year + 1), observed=False)
    factors = defaultdict(lambda: 1.0)
    one_day = dt.timedelta(days=1)
    for day, name in us_holidays.items():
        if "After" in name:
            continue
        for key, lift in HOLIDAY_LIFT.items():
            if key in name:
                factors[day] *= lift
                factors[day - one_day] *= PRE_HOLIDAY_RAMP
                if key in HOLIDAY_DIP_AFTER:
                    factors[day + one_day] *= DIP
    return factors


def make_notes(rng, start, end, as_of):
    """Returns (notes, event_factor). notes: list of dicts incl. truth fields."""
    days = [start + dt.timedelta(days=i) for i in range(3, (end - start).days)]
    used, notes = set(), []
    factor = defaultdict(lambda: 1.0)

    def pick(candidates):
        candidates = [day for day in candidates if day not in used]
        chosen = candidates[int(rng.integers(0, len(candidates)))]
        used.add(chosen)
        return chosen

    for etype, count in EVENT_COUNTS.items():
        candidates = ([day for day in days if day.weekday() in (4, 5)]
                      if etype == "home_game" else days)
        multiplier, also_day_before = EVENT_EFFECT[etype]
        for _ in range(count):
            event_day = pick(candidates)
            text = NOTE_TEMPLATES[etype][int(rng.integers(0, 4))].format(
                day=event_day.strftime("%A"))
            factor[event_day] *= multiplier
            affected = [event_day]
            if also_day_before:
                factor[event_day - dt.timedelta(days=1)] *= multiplier
                affected.append(event_day - dt.timedelta(days=1))
            notes.append(dict(note_date=max(start, event_day - dt.timedelta(days=int(rng.integers(1, 4)))),
                              note_text=text, label="event", event_type=etype,
                              event_date=event_day, multiplier=multiplier,
                              days_affected=";".join(day.isoformat() for day in affected)))
    for text, label in ([(t, "non_event") for t in NON_EVENT_NOTES[:N_NON_EVENT]]
                        + [(t, "ambiguous") for t in AMBIGUOUS_NOTES[:N_AMBIGUOUS]]):
        notes.append(dict(note_date=days[int(rng.integers(0, len(days)))], note_text=text,
                          label=label, event_type="", event_date="", multiplier="",
                          days_affected=""))
    # S3: the playoff game falls after the history, so it has no effect on past demand.
    friday = as_of + dt.timedelta(days=(4 - as_of.weekday()) % 7)
    notes.append(dict(note_date=as_of, note_text=S3_NOTE, label="event", event_type="home_game",
                      event_date=friday, multiplier=1.25,
                      days_affected=f"{friday - dt.timedelta(days=1)};{friday}".replace(" ", ""),
                      scenario="S3"))
    notes.sort(key=lambda n: (n["note_date"], n["note_text"]))
    for number, note in enumerate(notes, 1):
        note["note_id"] = f"N{number:03d}"
    return notes, factor, friday


# ---------------------------------------------------------------- simulation
def take(lots, qty, field):
    """Oldest-expiration-first allocation. Returns [(lot, amount)]."""
    taken = []
    for lot in sorted(lots, key=lambda lot: (lot["exp"], lot["delivery"])):
        if qty == 0:
            break
        amount = min(qty, lot["rem"])
        if amount:
            lot["rem"] -= amount
            lot[field] += amount
            qty -= amount
            taken.append((lot, amount))
    return taken


def simulate_item(item, end, holiday_by_day, event_by_day, rng):
    result = dict(lots=[], sales=[], discards=[], stockouts=[], demand=[], zero_days=[])
    lots, next_delivery, day = [], item.first_day, item.first_day
    one_day = dt.timedelta(days=1)
    while day <= end:
        if day == next_delivery:
            gap = int(rng.integers(DELIVERY_GAP[0], DELIVERY_GAP[1] + 1))
            next_delivery = day + dt.timedelta(days=gap)
            qty = max(1, int(round(item.base * min(gap, item.shelf) * rng.uniform(*DELIVERY_SIZE))))
            # Anchors stop regular deliveries so their hand-placed lots are the only open stock.
            if item.anchor is None or day <= end - dt.timedelta(days=item.shelf):
                lot = dict(item=item, delivery=day, exp=day + dt.timedelta(days=item.shelf),
                           recv=qty, rem=qty, sold=0, discarded=0, special=False)
                lots.append(lot)
                result["lots"].append(lot)
        # A lot is pulled on its expiration date before the store opens, so it is never
        # sold on that date. The leftover is discarded and scanned that day.
        for lot in lots:
            if lot["exp"] == day and lot["rem"] > 0:
                expired = lot["rem"]
                lot["rem"], lot["discarded"] = 0, lot["discarded"] + expired
                result["discards"].append((item, day, expired, "expired", [(lot, expired)]))
        lots = [lot for lot in lots if lot["exp"] > day and lot["rem"] > 0]
        if sum(lot["rem"] for lot in lots) == 0:
            result["zero_days"].append(day)
        weekday_factor = 1 + item.weekday_skew * (WEEKDAY[day.weekday()] - 1)
        expected = item.base * weekday_factor * holiday_by_day[day] * event_by_day[day]
        true_demand = max(0, int(round(expected * (1 + rng.normal(0, item.noise)))))
        stock = sum(lot["rem"] for lot in lots)
        sold = min(true_demand, stock)
        take(lots, sold, "sold")
        if true_demand > sold:
            result["stockouts"].append((item, day, true_demand - sold))
        result["sales"].append((item, day, sold))
        result["demand"].append((item, day, expected, true_demand, WEEKDAY[day.weekday()],
                                 holiday_by_day[day], event_by_day[day]))
        if rng.random() < DAMAGE_RATE and sum(lot["rem"] for lot in lots) > 0:
            damaged = min(sum(lot["rem"] for lot in lots),
                          int(rng.integers(1, int(round(1 / item.step)) + 1)))
            result["discards"].append((item, day, damaged, "damage",
                                       take(lots, damaged, "discarded")))
        lots = [lot for lot in lots if lot["rem"] > 0]
        day += one_day
    return result


# ------------------------------------------------------------------- output
def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def generate(out_dir, n_items=40, weeks=26, seed=42, start=dt.date(2026, 5, 18)):
    out_path = Path(out_dir)
    rng = np.random.default_rng(seed)
    end = start + dt.timedelta(days=weeks * 7 - 1)
    as_of = end + dt.timedelta(days=1)
    items = make_items(rng, n_items, start, end, weeks)
    holiday_by_day = holiday_factors(start, end)
    notes, event_by_day, friday = make_notes(rng, start, end, as_of)

    sims = [simulate_item(item, end, holiday_by_day, event_by_day, rng) for item in items]
    lots = [lot for sim in sims for lot in sim["lots"]]
    sales = [dict(item_id=item.item_id, sale_date=day, qty_sold=qty, _unit=item.unit, _item=item)
             for sim in sims for (item, day, qty) in sim["sales"]]
    discards = [dict(item_id=item.item_id, discard_date=day, qty=qty, _unit=item.unit,
                     _item=item, _reason=reason, _src=source)
                for sim in sims for (item, day, qty, reason, source) in sim["discards"]]

    # Hand-placed S1 to S3 lots (see make_items), received on the as-of morning, after
    # the sales history. Sizes are in steps (quarter-lb), written as lb * 4.
    sunday = friday + dt.timedelta(days=2)
    by_id = {i.item_id: i for i in items}
    special = [("S1", 12 * 4, as_of + dt.timedelta(days=5)),
               ("S2", 6 * 4, as_of + dt.timedelta(days=2)),
               ("S2", 8 * 4, as_of + dt.timedelta(days=6)),
               ("S3", 9 * 4, sunday)]
    for special_id, steps, expiration in special:
        lots.append(dict(item=by_id[special_id], delivery=as_of, exp=expiration, recv=steps,
                         rem=steps, sold=0, discarded=0, special=True))

    # Defect: a discard for an item with no stock that day.
    anchors = {"S1", "S2", "S3"}
    zero_stock_days = [(item, day) for sim, item in zip(sims, items)
                       if item.item_id not in anchors for day in sim["zero_days"]]
    for _ in range(int(rng.integers(DEFECT_COUNT[0], DEFECT_COUNT[1] + 1))):
        if zero_stock_days:
            item, day = zero_stock_days.pop(int(rng.integers(0, len(zero_stock_days))))
            discards.append(dict(item_id=item.item_id, discard_date=day,
                                 qty=int(round(1 / item.step)), _unit=item.unit, _item=item,
                                 _reason="no_matching_stock", _src=[]))
    # Assign ids in date order.
    lots.sort(key=lambda lot: (lot["delivery"], lot["item"].item_id))
    for number, lot in enumerate(lots, 1):
        lot["line_id"] = f"RCV{number:05d}"
    discards.sort(key=lambda row: (row["discard_date"], row["item_id"]))
    employee_ids = [f"E{1000 + int(num)}" for num in rng.choice(900, 12, replace=False)]
    for number, row in enumerate(discards, 1):
        row["scan_id"] = f"DSC{number:05d}"
        row["employee_id"] = employee_ids[int(rng.integers(0, len(employee_ids)))]
    sales.sort(key=lambda row: (row["sale_date"], row["item_id"]))

    receiving = [dict(line_id=lot["line_id"], item_id=lot["item"].item_id,
                      delivery_date=lot["delivery"], received_qty=lot["recv"],
                      _unit=lot["item"].unit, expiration_date=lot["exp"],
                      _special=lot["special"], _lot=lot) for lot in lots]

    defects, touched = [], set()

    def log(kind, feed, key, detail=""):
        defects.append(dict(defect_type=kind, feed=feed, row_key=key, detail=detail))

    def count():
        return int(rng.integers(DEFECT_COUNT[0], DEFECT_COUNT[1] + 1))

    for row in discards:
        if row["_reason"] == "no_matching_stock":
            touched.add(id(row))
            log("unmatched_discard", "discards", row["scan_id"], row["item_id"])
    # Defect: missing sales days (the row is gone; it is never a zero).
    candidates = [row for row in sales if row["item_id"] not in anchors
                  and start + dt.timedelta(days=14) <= row["sale_date"] <= end]
    for index in sorted(rng.choice(len(candidates), count(), replace=False), reverse=True):
        row = candidates[int(index)]
        sales.remove(row)
        log("missing_sales_day", "sales", f"{row['item_id']}|{row['sale_date']}")
    # Defect: delivery line with no expiration date.
    candidates = [row for row in receiving if row["item_id"] not in anchors]
    for index in rng.choice(len(candidates), count(), replace=False):
        row = candidates[int(index)]
        touched.add(id(row))
        log("missing_expiration", "receiving", row["line_id"])
        row["expiration_date"] = ""
    # Defect: malformed rows (corrupted in place, original value logged).
    # Per feed: (rows, quantity column, date column, function that builds a row's key).
    feeds = {"sales": (sales, "qty_sold", "sale_date",
                       lambda row: f"{row['item_id']}|{row['sale_date']}"),
             "receiving": (receiving, "received_qty", "delivery_date",
                           lambda row: row["line_id"]),
             "discards": (discards, "qty", "discard_date", lambda row: row["scan_id"])}
    kinds = ["negative_qty", "non_numeric_qty", "bad_date", "blank_item_id"]
    for number in range(count()):
        feed = list(feeds)[number % 3]
        rows, qty_field, date_field, key_of = feeds[feed]
        pool = [row for row in rows if row["item_id"] not in anchors and id(row) not in touched
                and not row.get("_special")]
        row = pool[int(rng.integers(0, len(pool)))]
        touched.add(id(row))
        kind = kinds[int(rng.integers(0, len(kinds)))]
        key = key_of(row)
        if kind == "negative_qty":
            row["_bad"] = (qty_field,
                           "-" + (qty_str(row["_unit"], row[qty_field]) if row[qty_field] else "1"))
        elif kind == "non_numeric_qty":
            row["_bad"] = (qty_field, "abc")
        elif kind == "bad_date":
            row["_bad"] = (date_field, "2026-13-45")
        else:
            row["_bad"] = ("item_id", "")
        log("malformed_row", feed, key, f"{kind} (was {row[row['_bad'][0]]})")

    def render(rows, qty_field, date_fields):
        rendered = []
        for row in rows:
            out_row = {key: value for key, value in row.items() if not key.startswith("_")}
            out_row[qty_field] = qty_str(row["_unit"], row[qty_field])
            for field in date_fields:
                out_row[field] = (out_row[field].isoformat()
                                  if hasattr(out_row[field], "isoformat") else out_row[field])
            if "_bad" in row:
                out_row[row["_bad"][0]] = row["_bad"][1]
            rendered.append(out_row)
        return rendered

    write_csv(out_path / "items.csv", ["item_id", "description", "selling_unit"],
              [dict(item_id=i.item_id, description=i.name, selling_unit=i.unit) for i in items])
    write_csv(out_path / "receiving.csv",
              ["line_id", "item_id", "delivery_date", "received_qty", "expiration_date"],
              render(receiving, "received_qty", ["delivery_date", "expiration_date"]))
    write_csv(out_path / "sales.csv", ["item_id", "sale_date", "qty_sold"],
              render(sales, "qty_sold", ["sale_date"]))
    write_csv(out_path / "discards.csv",
              ["scan_id", "item_id", "discard_date", "qty", "employee_id"],
              render(discards, "qty", ["discard_date"]))
    write_csv(out_path / "notes.csv", ["note_id", "note_date", "note_text"],
              [dict(note, note_date=note["note_date"].isoformat()) for note in notes])

    truth_dir = out_path / "truth"
    write_csv(truth_dir / "items_truth.csv",
              ["item_id", "base_demand_units", "weekday_skew_k", "shelf_life_days",
               "first_history_day", "anchor"],
              [dict(item_id=i.item_id, base_demand_units=round(i.base * i.step, 3),
                    weekday_skew_k=i.weekday_skew, shelf_life_days=i.shelf,
                    first_history_day=i.first_day.isoformat(), anchor=i.anchor or "")
               for i in items])
    write_csv(truth_dir / "demand_truth.csv",
              ["item_id", "date", "expected_demand", "true_demand", "weekday_mult",
               "holiday_factor", "event_factor"],
              [dict(item_id=item.item_id, date=day.isoformat(),
                    expected_demand=round(expected * item.step, 3),
                    true_demand=format(true_demand * item.step, "g"),
                    weekday_mult=weekday_mult, holiday_factor=holiday_factor,
                    event_factor=round(event_factor, 4))
               for sim in sims
               for (item, day, expected, true_demand, weekday_mult, holiday_factor,
                    event_factor) in sim["demand"]])
    write_csv(truth_dir / "lots_truth.csv",
              ["line_id", "item_id", "delivery_date", "expiration_date", "received", "sold",
               "discarded", "remaining", "hand_placed"],
              [dict(line_id=lot["line_id"], item_id=lot["item"].item_id,
                    delivery_date=lot["delivery"].isoformat(),
                    expiration_date=lot["exp"].isoformat(),
                    received=qty_str(lot["item"].unit, lot["recv"]),
                    sold=qty_str(lot["item"].unit, lot["sold"]),
                    discarded=qty_str(lot["item"].unit, lot["discarded"]),
                    remaining=qty_str(lot["item"].unit,
                                      lot["recv"] - lot["sold"] - lot["discarded"]),
                    hand_placed=lot["special"]) for lot in lots])
    write_csv(truth_dir / "discards_truth.csv", ["scan_id", "reason", "source_lines"],
              [dict(scan_id=row["scan_id"], reason=row["_reason"],
                    source_lines=";".join(f"{lot['line_id']}:{qty_str(row['_unit'], amount)}"
                                          for lot, amount in row["_src"])) for row in discards])
    write_csv(truth_dir / "stockouts_truth.csv", ["item_id", "date", "unmet_demand"],
              [dict(item_id=item.item_id, date=day.isoformat(),
                    unmet_demand=format(unmet * item.step, "g"))
               for sim in sims for (item, day, unmet) in sim["stockouts"]])
    write_csv(truth_dir / "events_truth.csv",
              ["note_id", "label", "event_type", "event_date", "multiplier", "days_affected",
               "scenario"],
              [dict(note, event_date=note["event_date"].isoformat() if note["event_date"] else "")
               for note in notes])
    write_csv(truth_dir / "defects.csv", ["defect_type", "feed", "row_key", "detail"], defects)
    with open(truth_dir / "scenarios.json", "w", encoding="utf-8") as json_file:
        json.dump({
            "as_of": as_of.isoformat(), "history_end": end.isoformat(),
            "S1": "12 lb lot expiring as_of+5, demand 1.6 lb/day",
            "S2": "lot A 6 lb expiring as_of+2, lot B 8 lb expiring as_of+6, demand 2 lb/day",
            "S3": f"9 lb lot expiring {sunday}, playoff game note dated as_of for {friday}, "
                  "demand 1.5 lb/day (my choice, not in the spec)"}, json_file, indent=2)

    summary = defaultdict(int)
    for defect in defects:
        summary[defect["defect_type"]] += 1
    return dict(as_of=as_of.isoformat(), items=len(items), sales_rows=len(sales),
                lots=len(lots), discards=len(discards), notes=len(notes), defects=dict(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--items", type=int, default=40)
    parser.add_argument("--weeks", type=int, default=26)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--start", type=dt.date.fromisoformat, default=dt.date(2026, 5, 18))
    parser.add_argument("--out", default="data/generated")
    args = parser.parse_args()
    print(json.dumps(generate(args.out, args.items, args.weeks, args.seed, args.start),
                     indent=2))


if __name__ == "__main__":
    main()
