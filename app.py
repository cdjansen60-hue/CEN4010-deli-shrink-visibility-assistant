"""Review dashboard (C7). Run it with: streamlit run app.py

The page holds no rules and writes nothing itself. It reads through src/views.py and changes
things only through src/review.py, which checks the signed-in account and writes the audit row.
Streamlit enforces nothing, so a hidden button is a convenience, never the protection.

Settings: DELI_DB (the database file, default data/deli.db). Accounts are made with
`python -m src.access add-user`. With no ANTHROPIC_API_KEY the notes are read by a rule-based
stand-in, and the page says so wherever a note's interpretation is shown.
"""
import datetime as dt
import html
import os

import streamlit as st
from dotenv import load_dotenv

from src import access, review, views
from src.db import connect, initialize
from src.interpreter import make_interpreter, mock_keywords
from src.notes import DIRECTIONS, EDITABLE_FIELDS, EVENT_TYPES, MAGNITUDES
from src.pipeline_config import load_config

STATUSES = ("open", "reviewed", "dismissed", "expired")
COMPARISONS = {"the previous run": views.COMPARE_PREVIOUS,
               "the run nearest a week earlier": views.COMPARE_WEEK}
ACTION_LABELS = {"order_reduced": "Order reduced", "rotation_tightened": "Rotation tightened",
                 "stock_moved": "Stock moved", "other": "Other"}
REFRESH_WARNING = ("Refreshing re-runs the forecast and usually takes under 20 seconds. This page "
                   "will not respond until it finishes. Other signed-in users are not affected.")

st.set_page_config(page_title="Deli Shrink Visibility Assistant", layout="wide")


# ------------------------------------------------------------------ small helpers
def flash(message, kind="success"):
    st.session_state.setdefault("flash", []).append((kind, message))


def show_flash():
    for kind, message in st.session_state.pop("flash", []):
        {"success": st.success, "error": st.error, "info": st.info}[kind](message)


def attempt(action, success_message=None):
    """Run a change through the review layer. A refusal is shown, never raised at the user."""
    try:
        result = action()
    except (access.AccessDenied, review.ReviewError) as error:
        flash(str(error), "error")
        st.rerun()          # messages are shown at the top of the next run
        return None
    if success_message:
        flash(success_message)
    return result if result is not None else True


def tier_caption(shown):
    return f"{shown.text}  ·  {shown.tier_name}"


# ------------------------------------------------------------------ sign-in
def render_sign_in(connection, access_config):
    st.title("Deli Shrink Visibility Assistant")
    st.caption("Decision support only. It never orders, rotates, discards or marks anything down.")
    with st.form("sign_in"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")
    if submitted:
        try:
            st.session_state["user"] = access.authenticate(connection, access_config, username,
                                                           password)
            st.rerun()
        except access.AccessDenied as error:
            st.error(str(error))


# ------------------------------------------------------------------ sidebar and header
def render_account_bar(connection, access_config, config, user, is_manager):
    """Who is signed in, the Refresh forecasts button (managers only) and Sign out, in one row
    across the top so the tables below get the whole width of the page."""
    who, refresh_slot, sign_out = st.columns([6, 2, 1])
    role_note = "" if is_manager else ". Your role is read-only."
    who.caption(f"Signed in as **{user.display_name}** ({user.role}, {user.store_id} / "
                f"{user.department}){role_note}")
    confirming = is_manager and st.session_state.get("confirm_refresh")
    if is_manager and not confirming and refresh_slot.button(
            "Refresh forecasts",
            help="A confirmed event reaches the forecast at the next refresh or daily run."):
        st.session_state["confirm_refresh"] = True
        st.rerun()
    if sign_out.button("Sign out"):
        st.session_state.pop("user", None)
        st.rerun()
    if confirming:
        st.warning(REFRESH_WARNING)
        yes, no, _ = st.columns([1, 1, 6])
        if yes.button("Refresh now", key="refresh-now"):
            st.session_state["confirm_refresh"] = False
            with st.spinner("Refreshing the forecasts..."):
                result = attempt(lambda: review.refresh(connection, access_config, user, config))
            if result:
                flash(f"Refreshed: run {result.run_id}, {len(result.flags)} flags, "
                      f"{result.forecast_source} forecast.")
            st.rerun()
        if no.button("Cancel", key="refresh-cancel"):
            st.session_state["confirm_refresh"] = False
            st.rerun()


def render_run_header(header, stale=False):
    compared = (f"Compared with run {header.previous_run_id} (data as of {header.previous_as_of})."
                if header.previous_run_id else "No earlier run to compare with.")
    st.markdown(f"<div style='font-size:2.2rem;font-weight:700;line-height:1.15'>"
                f"{'Last good data:' if stale else 'Data as of'} {header.as_of:%a} {header.as_of}</div>",
                unsafe_allow_html=True)
    st.markdown(f"Run {header.run_id}, started {header.started_at[:16].replace('T', ' ')} UTC. "
                f"Dates here are the data's dates, not today's.  \n{header.forecast_label}.  \n{compared}")
    if header.forecast_reason:
        st.caption(header.forecast_reason)
    for label, dates, who in header.events_confirmed_since:
        st.info(f"Confirmed since the previous run: {label}, {dates} (by {who}).")


# ------------------------------------------------------------------ flags
LEGEND = ("Columns marked *projected* or *est.* are the system's estimates (tier 2 in the design "
          "report), never observed facts. Everything else is recorded in the deli's files (tier 1).")


def spread_text(low, high):
    """' (0.0 to 4.0 lb)' for a projected range, or nothing when the baseline made the flag."""
    if low is None or high is None:
        return ""
    unit = high.unit
    return f" ({views.num_text(low.value, unit)} to {views.qty_text(high.value, unit)})"


def flag_table(rows):
    return [{
        "Priority": row.rank,
        "Item": row.item_description,
        "Lot": row.line_id,
        "Expires in": row.days_to_expiration.text,
        "Unsold at expiry (projected)": row.projected_unsold.text
                                        + spread_text(row.projected_low, row.projected_high),
        "Reason": row.reason,
        "Status": row.status,
        "Change": views.describe_change(row.change),
        "Events": views.describe_chips(row.chips),
    } for row in rows]


# Widths are in pixels and add up to about 1,350. The table does not shrink to fit, so the order
# matters on a narrow window: the Reason sits beside the number it explains, and Change and
# Events, which a manager can also read in the flag's detail, are last.
FLAG_COLUMNS = {
    "Priority": st.column_config.NumberColumn(
        "Priority", width=70, format="%d",
        help="1 is the most urgent: the lot that expires soonest. Lots that expire on the same "
             "day are ordered by how much is projected to go unsold, largest first."),
    "Item": st.column_config.TextColumn("Item", width=170),
    "Lot": st.column_config.TextColumn("Lot", width=90),
    "Expires in": st.column_config.TextColumn("Expires in", width=80),
    "Unsold at expiry (projected)": st.column_config.TextColumn(
        "Unsold at expiry (projected)", width=190,
        help="What is projected to be left when the lot expires, with the likely range."),
    "Reason": st.column_config.TextColumn("Reason", width=360),
    "Status": st.column_config.TextColumn("Status", width=70),
    "Change": st.column_config.TextColumn("Change", width=190),
    "Events": st.column_config.TextColumn("Events", width=170),
}


def overview_table(rows):
    def when(row):
        if row.expiration_date is None:
            return "none recorded"
        return f"{row.expiration_date} ({row.days_to_expiration.text})"

    return [{
        "Item": row.item_description,
        "Lot": row.line_id,
        "Expires": when(row),
        "On hand (est.)": row.estimated_stock.text,
        "Will sell (projected)": row.will_sell.text if row.will_sell else "",
        "Unsold at expiry (projected)": (row.unsold.text + spread_text(row.low, row.high)
                                         if row.unsold else ""),
        "Status": row.status,
        "Change": views.describe_change(row.change) if row.change else "",
    } for row in rows]


OVERVIEW_COLUMNS = {
    "Item": st.column_config.TextColumn("Item", width=150),
    "Lot": st.column_config.TextColumn("Lot", width=85),
    "Expires": st.column_config.TextColumn("Expires", width=135),
    "On hand (est.)": st.column_config.TextColumn("On hand (est.)", width=100),
    "Will sell (projected)": st.column_config.TextColumn(
        "Will sell (projected)", width=120,
        help="What is projected to sell before the lot expires: on hand less what is left over."),
    "Unsold at expiry (projected)": st.column_config.TextColumn(
        "Unsold at expiry (projected)", width=170,
        help="What is projected to be left when the lot expires, with the likely range. Flags are "
             "decided on this number."),
    "Status": st.column_config.TextColumn("Status", width=240),
    "Change": st.column_config.TextColumn("Change", width=175),
}
SHOW_OPTIONS = ("All lots", "Flagged only", "Not flagged")


ROW_PIXELS = 35


def table_height(row_count, most=None):
    """A height that shows every row, so the table does not scroll inside itself. `most` caps it
    for a long table, which then scrolls."""
    full = ROW_PIXELS * (row_count + 1) + 3
    return min(full, most) if most else full


def render_overview(connection, compare):
    summary = views.overview(connection, compare)
    if summary is None:
        st.info("No run yet. Run `python -m src.risk` or ask a manager to refresh.")
        return
    left, right = st.columns([3, 7])
    show = left.selectbox("Show", SHOW_OPTIONS)
    with right:
        st.write(f"{summary.lots} lots with stock: **{summary.flagged} flagged**, "
                 f"{summary.not_evaluated} not projected (see Status). Flags are on the Flags tab.")
        st.caption(LEGEND)
    rows = [row for row in summary.rows
            if show == SHOW_OPTIONS[0] or (row.flagged == (show == SHOW_OPTIONS[1]))]
    if rows:
        st.dataframe(overview_table(rows), hide_index=True, width="stretch",
                     column_config=OVERVIEW_COLUMNS, height=table_height(len(rows), most=700))
    else:
        st.write("No lots match.")


def render_flags(connection, access_config, user, is_manager, compare):
    left, right = st.columns([4, 6])
    statuses = left.multiselect("Show flags that are", STATUSES, default=list(STATUSES))
    flags = views.flag_list(connection, compare, set(statuses))
    if flags is None:
        st.info("No run yet. Run `python -m src.risk` or ask a manager to refresh.")
        return
    with right:
        st.write(f"**{len(flags.rows)} flags**, soonest expiration first.")
        st.caption(LEGEND)
    if flags.rows:
        st.dataframe(flag_table(flags.rows), hide_index=True, width="stretch",
                     column_config=FLAG_COLUMNS, height=table_height(len(flags.rows)))
    else:
        st.write("No flags match.")
    if flags.cleared:
        with st.expander(f"Cleared since the last run ({len(flags.cleared)})"):
            for cleared in flags.cleared:
                st.write(f"**{cleared.item_description}**, lot {cleared.line_id}, was "
                         f"{cleared.previous_projected.text} projected unsold. {cleared.why}")
    if flags.rows:
        labels = {f"{row.rank}. {row.item_description}, lot {row.line_id}": row for row in flags.rows}
        chosen = st.selectbox("Open a flag", list(labels))
        render_flag_detail(connection, access_config, user, is_manager, labels[chosen], compare,
                           flags.header)


def reason_box(reason):
    """The flag's reason, set apart from the text around it."""
    st.markdown(f"<div style='font-size:1.15rem;font-weight:600;border:1px solid #bbb;"
                f"padding:8px 14px;margin:4px 0 10px;border-radius:6px'>"
                f"{html.escape(reason)}</div>", unsafe_allow_html=True)


def render_flag_detail(connection, access_config, user, is_manager, row, compare, header):
    basis = views.flag_basis(connection, row.flag_id, compare)
    st.subheader(f"{row.item_description}, lot {row.line_id}")
    reason_box(row.reason)
    status = f"**Status: {row.status}**"
    if row.status_by:
        status += f" (by {row.status_by}, {row.status_at[:16].replace('T', ' ')} UTC)"
    st.write(status)
    if row.dismissal_note:
        st.warning(row.dismissal_note)
    if row.change is not None:
        st.write(f"Change since run {header.previous_run_id}: {views.describe_change(row.change)}")
    if row.without_events_line:
        st.write(row.without_events_line)

    lot_col, forecast_col = st.columns(2)
    with lot_col:
        st.markdown("**1. The lot** (what was recorded)")
        st.write(f"Received: {tier_caption(basis.lot.received_qty)}")
        st.write(f"Received on {basis.lot.receipt_date}, expires {basis.lot.expiration_date}, "
                 f"from {basis.lot.source_file}  ·  recorded (tier 1)")
        st.markdown("**4. Stock allocation**")
        st.write(basis.allocation.assumption)
        st.write(f"Estimated stock of this lot: {tier_caption(basis.allocation.this_lot_estimate)}")
        for other in basis.allocation.other_lots:
            expires = other.expiration_date or "no expiration date"
            estimate = f", estimated {other.estimated_stock.text}  ·  projected (tier 2)" if other.estimated_stock else ""
            st.caption(f"Other lot {other.line_id}: received {other.received_qty.text}, "
                       f"expires {expires}{estimate}")
    with forecast_col:
        st.markdown("**2. The forecast** (per day until the lot expires)")
        st.caption(f"{basis.forecast.source} forecast, projected (tier 2)"
                   + (f"  ·  {basis.forecast.model_version}" if basis.forecast.model_version else "")
                   + f"  ·  {basis.forecast.reason}")
        st.dataframe([{
            "Day": str(day.day), "Baseline (projected)": day.baseline.text,
            "10th pct (projected)": day.p10.text if day.p10 else "",
            "Median (projected)": day.p50.text if day.p50 else "",
            "90th pct (projected)": day.p90.text if day.p90 else ""} for day in basis.forecast.days],
            hide_index=True, width="stretch")
        st.write(f"Expected demand until expiry: {tier_caption(basis.forecast.expected_demand)}")
        if basis.forecast.change:
            change = basis.forecast.change
            note = "" if change.same_source else " (the forecast source changed, so this is not like for like)"
            st.write(f"Run {header.previous_run_id} expected {change.before.text} for the same days "
                     f"({change.change.text if change.change else 'n/a'}){note}.")

    st.markdown("**3. Context used**")
    if basis.context.holidays:
        st.write("Holidays: " + "; ".join(f"{name} ({day})" for day, name in basis.context.holidays)
                 + "  ·  recorded (tier 1)")
    for event in basis.context.events:
        effect = f", the model's estimate {event.effect.text} (projected, tier 2)" if event.effect else \
            ", no effect learned (too little history)"
        st.write(f"{event.label} {event.dates}, {event.direction}/{event.magnitude}, confirmed by "
                 f"{event.decided_by}{effect}. \"{event.rationale}\"")
    if basis.context.events_note:
        st.write(basis.context.events_note)

    if not is_manager:
        st.caption("Your role is read-only, so there are no review controls.")
        return
    render_review_controls(connection, access_config, user, row)


def render_review_controls(connection, access_config, user, row):
    st.markdown("**Review** (recorded only; nothing is ordered, rotated, discarded or marked down)")
    buttons = st.columns(3)
    if row.status in ("open", "dismissed") and buttons[0].button("Mark reviewed", key=f"rev{row.flag_id}"):
        attempt(lambda: review.review_flag(connection, access_config, user, row.flag_id, "reviewed"),
                "Marked reviewed.")
        st.rerun()
    if row.status in ("reviewed", "dismissed") and buttons[1].button("Reopen", key=f"reo{row.flag_id}"):
        attempt(lambda: review.review_flag(connection, access_config, user, row.flag_id, "reopened"),
                "Reopened.")
        st.rerun()
    with st.form(f"dismiss{row.flag_id}"):
        reason = st.text_input("Reason for dismissing (required)")
        if st.form_submit_button("Dismiss"):
            if attempt(lambda: review.review_flag(connection, access_config, user, row.flag_id,
                                                  "dismissed", reason), "Dismissed."):
                st.rerun()
    with st.form(f"action{row.flag_id}"):
        st.write("Record an action you took outside this system")
        kind = st.selectbox("What was done", list(ACTION_LABELS), format_func=ACTION_LABELS.get)
        detail = st.text_input("Details (required for Other)")
        if st.form_submit_button("Record action"):
            if attempt(lambda: review.record_action(connection, access_config, user, row.flag_id,
                                                    kind, detail), "Action recorded."):
                st.rerun()


# ------------------------------------------------------------------ notes and events
CONFIRMED_MARK, WAITING_MARK, HOLIDAY_MARK = "\U0001F7E2", "\U0001F7E1", "\u2605"
REJECTED_MARK, NOT_AN_EVENT_MARK = "\U0001F534", "\u26AA"
# One convention everywhere an event appears: green is confirmed, yellow is waiting for a
# decision, red is rejected. The calendar uses the same dots.
GREEN, YELLOW, RED = "#2e9e4f", "#e6b800", "#c0392b"
STATUS_COLOR = {"confirmed": GREEN, "edited": GREEN, "proposed": YELLOW, "rejected": RED}
STATUS_MARK = {"confirmed": CONFIRMED_MARK, "edited": CONFIRMED_MARK, "proposed": WAITING_MARK,
               "rejected": REJECTED_MARK}
STATUS_WORDS = {"confirmed": "confirmed", "edited": "confirmed with changes",
                "proposed": "waiting for a decision", "rejected": "rejected"}
BUTTON_CSS = f"""
<style>
[class*="st-key-event-confirm-"] button {{ background: {GREEN}; border-color: {GREEN}; color: #fff; }}
[class*="st-key-event-confirm-"] button:hover {{ background: #27863f; border-color: #27863f; color: #fff; }}
[class*="st-key-event-reject-"] button {{ background: {RED}; border-color: {RED}; color: #fff; }}
[class*="st-key-event-reject-"] button:hover {{ background: #a93226; border-color: #a93226; color: #fff; }}
.st-key-refresh-now button {{ background: {GREEN}; border-color: {GREEN}; color: #fff; }}
.st-key-refresh-now button:hover {{ background: #27863f; border-color: #27863f; color: #fff; }}
.st-key-refresh-cancel button {{ background: {RED}; border-color: {RED}; color: #fff; }}
.st-key-refresh-cancel button:hover {{ background: #a93226; border-color: #a93226; color: #fff; }}
</style>
"""
CALENDAR_LEGEND = (f"{CONFIRMED_MARK} a confirmed event, {WAITING_MARK} an event waiting for a "
                   f"manager's decision, {HOLIDAY_MARK} a holiday, [n] the data's today. Click a day "
                   "to see what is on it. Click a later day to select a range of days.")


def pick_day(day):
    """Click a day: the first click starts a selection, a later day ends it, the same day clears it,
    and an earlier day starts again."""
    start, end = st.session_state.get("cal_start"), st.session_state.get("cal_end")
    if start is None or end is not None:
        start, end = day, None
    elif day == start:
        start = None
    elif day > start:
        end = day
    else:
        start, end = day, None
    st.session_state["cal_start"], st.session_state["cal_end"] = start, end


def selected_days():
    start, end = st.session_state.get("cal_start"), st.session_state.get("cal_end")
    return start, (end or start)


def day_label(cell):
    number = f"[{cell.day.day}]" if cell.is_today else str(cell.day.day)
    marks = (CONFIRMED_MARK if cell.confirmed else "") + (WAITING_MARK if cell.waiting else "") \
        + (HOLIDAY_MARK if cell.holidays else "")
    return f"{number} {marks}".strip()


def day_help(cell):
    lines = [f"{label} (confirmed)" for label in cell.confirmed]
    lines += [f"{label} (waiting for a decision)" for label in cell.waiting]
    lines += [f"Holiday: {name}" for name in cell.holidays]
    return "\n".join(lines) or None


def shift_month(months):
    year, month = st.session_state["cal_month"]
    index = year * 12 + (month - 1) + months
    st.session_state["cal_month"] = (index // 12, index % 12 + 1)


def render_calendar(connection, access_config, config, user, is_manager, interpreter):
    try:
        today = review.data_today(connection)
    except review.ReviewError:
        st.info("No data is loaded yet, so there is nothing to show on a calendar.")
        return
    st.session_state.setdefault("cal_month", (today.year, today.month))
    month = views.calendar_month(connection, *st.session_state["cal_month"])
    start, end = selected_days()

    calendar_slot, side_slot = st.columns([3, 2])
    with calendar_slot:
        previous, title, following, jump = st.columns([1, 4, 1, 2])
        if previous.button("\u25C0", key="cal-prev", help="The month before"):
            shift_month(-1)
            st.rerun()
        title.markdown(f"<div style='text-align:center;font-weight:600;font-size:1.1rem'>{month.title}</div>",
                       unsafe_allow_html=True)
        if following.button("\u25B6", key="cal-next", help="The next month"):
            shift_month(1)
            st.rerun()
        if jump.button("Go to latest date with data", key="cal-today"):
            st.session_state["cal_month"] = (today.year, today.month)
            st.session_state["cal_start"], st.session_state["cal_end"] = today, None
            st.rerun()

        for column, name in zip(st.columns(7), ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
            column.markdown(f"<div style='text-align:center;color:#888'>{name}</div>", unsafe_allow_html=True)
        for week in month.weeks:
            for column, cell in zip(st.columns(7), week):
                if not cell.in_month:
                    continue
                chosen = start is not None and start <= cell.day <= end
                if column.button(day_label(cell), key=f"cal-{cell.day.isoformat()}", help=day_help(cell),
                                 type="primary" if chosen else "secondary", width="stretch"):
                    pick_day(cell.day)
                    st.rerun()
        st.caption(CALENDAR_LEGEND)

    with side_slot:
        if start is not None:
            render_day(connection, start, end)
        render_note_form(connection, access_config, config, user, is_manager, interpreter, start, end)


def event_box(event):
    """An event as a box edged and tinted by its status (green confirmed, yellow waiting, red
    rejected). Everything that came from a person or the interpreter is escaped."""
    color = STATUS_COLOR[event.status]
    who = f" by {html.escape(event.decided_by)}" if event.decided_by else ""
    lines = [f"<b>{html.escape(event.label)}</b>, {html.escape(event.dates)} &middot; "
             f"<b style='color:{color}'>{STATUS_WORDS[event.status]}</b>{who}",
             f"{html.escape(event.direction)}, {html.escape(event.magnitude)}. {html.escape(event.rationale)}"]
    if event.original:
        was = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in event.original.items()
                        if k != "rationale")
        lines.append(f"<span style='color:#666'>Proposed originally: {html.escape(was)}</span>")
    lines.append(f"<span style='color:#666'>{html.escape(event.effect_text)}</span>")
    st.markdown(
        f"<div style='border-left:6px solid {color};background:{color}1f;padding:6px 12px;margin:4px 0;border-radius:4px'>"
        + "<br>".join(lines) + "</div>", unsafe_allow_html=True)


def render_day(connection, start, end):
    detail = views.day_detail(connection, start)
    span = f"{start:%a} {start}" + (f" to {end:%a} {end}" if end != start else "")
    st.markdown(f"**{span}**" + ("  (showing the first day)" if end != start else ""))
    if detail.holidays:
        st.write("Holiday: " + ", ".join(detail.holidays))
    for event in detail.events:
        event_box(event)
    for note in detail.notes:
        st.caption(f"Note {note.note_id} written this day: {note.text}")
    if not (detail.holidays or detail.events or detail.notes):
        st.write("Nothing is recorded for this day.")


def render_note_form(connection, access_config, config, user, is_manager, interpreter, start, end):
    if not is_manager:
        st.caption("Your role is read-only: you can read notes and events but not write or decide.")
        return
    allowed = True
    if start is None:
        label = "Write a note about something that could change sales (a game, a storm, a promotion)"
    else:
        first, last = review.event_window(connection, config)
        allowed = first <= start and end <= last
        span = f"{start}" + (f" to {end}" if end != start else "")
        label = f"What is happening on {span}? You do not need to type the date."
        if not allowed:
            st.info(f"An event can be entered from {first} to {last}.")
        if st.button("Clear the selected day", key="cal-clear"):
            st.session_state["cal_start"], st.session_state["cal_end"] = None, None
            st.rerun()
    with st.form("new_note"):
        text = st.text_area(label)
        if st.form_submit_button("Submit note", disabled=not allowed):
            result = attempt(lambda: review.submit_note(
                connection, access_config, user, text, interpreter, config,
                event_start=start, event_end=end if start is not None and end != start else None))
            if result:
                flash(f"{result.note_id}: {result.message}", "info")
                st.rerun()


MOCK_KIND_NAMES = {"severe_weather": "severe weather", "promotion": "promotion",
                   "festival": "festival", "home_game": "home game"}


def mock_keyword_text():
    return "; ".join(f"{MOCK_KIND_NAMES.get(kind, kind)}: {', '.join(words)}"
                     for kind, words in mock_keywords().items())


def render_notes(connection, access_config, config, user, is_manager, interpreter):
    if interpreter.version.startswith("mock"):
        st.warning("Mock interpreter: no ANTHROPIC_API_KEY is set, so notes are read by a "
                   "rule-based stand-in, not a language model. It recognizes only these words, "
                   "as whole words: " + mock_keyword_text() + ". A note also needs a day: pick "
                   "one on the calendar, or write a weekday, \"today\", \"tomorrow\" or \"this "
                   "weekend\". Words like \"might\" or \"not sure\" make it not an event. To have notes read by a "
                   "language model instead, copy .env.example to .env, put an Anthropic API key in "
                   "ANTHROPIC_API_KEY, and restart the dashboard.")
    else:
        st.caption(f"Notes are read by {interpreter.label()}. Only the note text and the data's "
                   "date are sent.")
    render_calendar(connection, access_config, config, user, is_manager, interpreter)
    if is_manager and any(note.status == "pending" for note in views.notes_view(connection)) \
            and st.button("Try the pending notes again"):
        attempt(lambda: review.retry_pending_notes(connection, access_config, user,
                                                   interpreter, config), "Tried again.")
        st.rerun()
    st.markdown("**All notes and events**")
    for note in views.notes_view(connection):
        render_note(connection, access_config, config, user, is_manager, note)


def render_note(connection, access_config, config, user, is_manager, note):
    candidate = note.candidate
    mark = STATUS_MARK[candidate.status] if candidate else NOT_AN_EVENT_MARK
    title = f"{mark} {note.note_id} ({note.note_date}): {note.text[:70]}"
    with st.expander(title, expanded=bool(candidate and candidate.status == "proposed")):
        st.write(note.text)
        if note.interpreter:
            st.caption(f"Read by: {note.interpreter}")
        if candidate is None:
            st.write({"no_event": f"Not an event: {note.rationale}",
                      "needs_rewrite": f"Could not be read ({note.rationale}). Please rewrite it.",
                      "pending": "Waiting for the interpreter."}.get(note.status, note.status))
            return
        event_box(candidate)
        if candidate.status == "proposed" and is_manager:
            render_event_controls(connection, access_config, config, user, candidate)


def render_event_controls(connection, access_config, config, user, candidate):
    key = candidate.candidate_id
    confirm, reject, _ = st.columns([1, 1, 6])
    if confirm.button("Confirm", key=f"event-confirm-{key}"):
        attempt(lambda: review.decide_event(connection, access_config, user, key, "confirm"),
                "Confirmed. It reaches the forecast at the next refresh.")
        st.rerun()
    if reject.button("Reject", key=f"event-reject-{key}"):
        attempt(lambda: review.decide_event(connection, access_config, user, key, "reject"),
                "Rejected.")
        st.rerun()
    with st.form(f"edit{key}"):
        st.write("Or confirm it with changes")
        event_type = st.selectbox("Type", EVENT_TYPES, index=EVENT_TYPES.index(candidate.event_type))
        direction = st.selectbox("Direction", DIRECTIONS, index=DIRECTIONS.index(candidate.direction))
        magnitude = st.selectbox("Magnitude", MAGNITUDES, index=MAGNITUDES.index(candidate.magnitude))
        start_text = candidate.dates.split(" to ")[0]
        end_text = candidate.dates.split(" to ")[-1]
        start = st.date_input("Starts", dt.date.fromisoformat(start_text))
        end = st.date_input("Ends", dt.date.fromisoformat(end_text))
        if st.form_submit_button("Confirm with changes", key=f"event-confirm-changes-{key}"):
            changes = {"event_type": event_type, "direction": direction, "magnitude": magnitude,
                       "start_date": start, "end_date": end}
            changes = {name: value for name, value in changes.items() if name in EDITABLE_FIELDS}
            if attempt(lambda: review.decide_event(connection, access_config, user, key, "edit",
                                                   config, changes), "Confirmed with your changes."):
                st.rerun()


# ------------------------------------------------------------------ exceptions and log
def render_exceptions(connection, access_config, user, is_manager):
    show_resolved = st.checkbox("Also show resolved")
    items = views.exceptions_view(connection, status=None if show_resolved else "open")
    if not items:
        st.write("No exceptions.")
        return
    st.dataframe([{"Id": item.exception_id, "Type": item.type, "Record": item.record_ref,
                   "Reason": item.reason, "Status": item.status, "Raised": item.created_at[:16],
                   "Resolved by": item.resolved_by or "", "Note": item.resolution_note or ""}
                  for item in items], hide_index=True, width="stretch")
    open_items = [item for item in items if item.status == "open"]
    if is_manager and open_items:
        with st.form("resolve"):
            chosen = st.selectbox("Resolve", [f"{i.exception_id}: {i.type} {i.record_ref}"
                                              for i in open_items])
            note = st.text_input("What was done (required)")
            if st.form_submit_button("Mark resolved"):
                exception_id = int(chosen.split(":")[0])
                if attempt(lambda: review.resolve_exception(connection, access_config, user,
                                                            exception_id, note), "Marked resolved."):
                    st.rerun()


CALIBRATION_NOTE = ("Discards are matched to projections by item and week only. A discard scan records "
                    "no lot, no expiration date and no reason, so discards of every kind (expired, "
                    "damaged) are counted, and no discard is tied to a lot.")


def signed(shown):
    return views.signed_text(shown.value, shown.unit) if shown is not None else "not projected"


def calibration_table(week):
    return [{"Item": row.item_description,
             "Lots expired": row.lots_expired,
             "Projected unsold (projected)": row.projected.text if row.projected else "not projected",
             "Discarded (recorded)": row.discarded.text,
             "Variance (projected)": signed(row.variance),
             "Lots with a projection": f"{row.lots_projected} of {row.lots_expired}",
             "Over threshold": "yes" if row.over else ""} for row in week.rows]


def render_reports(connection):
    report = views.calibration_report(connection)
    st.subheader("Weekly calibration: projected unsold against discarded")
    lead = report.lead_days
    st.caption((f"Each lot's projection is the one shown {lead} days before it expired. " if lead else "")
               + "Variance is discarded minus projected: positive means more was thrown out than "
               "expected. " + CALIBRATION_NOTE)
    if not report.weeks:
        st.info("No week has been calibrated yet. A week is calibrated by the first run after it "
                "ends (Monday to Sunday), starting with the first full week after the first run.")
        return
    st.markdown("**Recurring patterns** (an item over its weekly discard threshold, at least one "
                "unit and 10% of that week's receipts, three or more weeks in a row)")
    if not report.patterns:
        st.write("No recurring pattern in the calibrated weeks.")
    for pattern in report.patterns:
        with st.expander(f"{pattern.item_description}: {pattern.weeks} weeks, {pattern.first_week} to "
                         f"{pattern.last_day}, {pattern.total_discarded.text} discarded"):
            st.dataframe([{"Scan": scan.scan_id, "Date": str(scan.discard_date),
                           "Discarded (recorded)": scan.qty.text} for scan in pattern.scans],
                         hide_index=True, width="stretch")
    st.markdown("**Weeks**, newest first")
    for index, week in enumerate(report.weeks):
        totals = "; ".join(f"{unit}: projected {proj.text if proj else 'n/a'}, discarded {disc.text}"
                           for unit, proj, disc in week.totals) or "nothing expired or discarded"
        with st.expander(f"Week of {week.week_start} to {week.week_end}: {totals}", expanded=index == 0):
            if week.rows:
                st.dataframe(calibration_table(week), hide_index=True, width="stretch",
                             height=table_height(len(week.rows), most=600))
            else:
                st.write("Nothing expired or was discarded this week.")


def render_log(connection):
    entries = views.action_log(connection)
    if not entries:
        st.write("Nothing recorded yet.")
        return
    st.dataframe([{"When (UTC)": e.at[:19].replace("T", " "), "Who": e.who, "What": e.what,
                   "Item": e.item_description, "Lot": e.line_id, "Detail": e.detail}
                  for e in entries], hide_index=True, width="stretch")


# ------------------------------------------------------------------ the page
def main():
    load_dotenv()
    config = load_config()
    access_config = access.load_access_config()
    connection = connect(os.environ.get("DELI_DB", "data/deli.db"))
    try:
        initialize(connection)
        user = st.session_state.get("user")
        if user is None:
            render_sign_in(connection, access_config)
            return
        try:
            user = access.authorize(connection, access_config, user, "view")
        except access.AccessDenied as error:
            st.session_state.pop("user", None)
            st.error(str(error))
            return
        is_manager = user.role == "manager"
        interpreter = make_interpreter(config)
        st.title("Deli Shrink Visibility Assistant")
        # Everything above the tabs that comes and goes (the refresh warning, a result message)
        # lives inside a container made here, so the tabs never move down the page. Streamlit
        # forgets which tab was open when an element appears above them.
        bar_slot, flash_slot, stale_slot = st.container(), st.container(), st.container()
        with bar_slot:
            st.markdown(BUTTON_CSS, unsafe_allow_html=True)
            render_account_bar(connection, access_config, config, user, is_manager)
        with flash_slot:
            show_flash()
        state = views.page_state(connection)
        with stale_slot:
            if state is not None:
                (st.error if state.stale else st.warning)(state.message)
        compare_slot, info_slot = st.columns([3, 7])
        compare_name = compare_slot.selectbox("Compare with", list(COMPARISONS))
        compare = COMPARISONS[compare_name]
        header = views.run_header(connection, None, compare)
        if header is not None:
            with info_slot:
                render_run_header(header, stale=bool(state and state.stale))
        overview_tab, flags_tab, notes_tab, exceptions_tab, log_tab, reports_tab = st.tabs(
            ["Overview", "Flags", "Notes and events", "Exceptions", "Action log", "Reports"])
        with overview_tab:
            render_overview(connection, compare)
        with flags_tab:
            render_flags(connection, access_config, user, is_manager, compare)
        with notes_tab:
            render_notes(connection, access_config, config, user, is_manager, interpreter)
        with exceptions_tab:
            render_exceptions(connection, access_config, user, is_manager)
        with log_tab:
            render_log(connection)
        with reports_tab:
            render_reports(connection)
    finally:
        connection.close()


main()
