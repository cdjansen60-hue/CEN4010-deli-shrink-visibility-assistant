"""What only the page can show (design draft D9): a denied user sees nothing, the mock label is
there, the tier tags are on the page, a staff user has no controls, a refresh needs a second
click. The rules themselves are tested at the layer (test_access, test_review, test_views)."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.access import authenticate
from src.risk import run_risk
from tests.dashboard_data import (ACCESS, PASSWORD, Model, build_store, confirm_event_in_store, one,
                                  use_model)
from tests.risk_data import CONFIG, day

APP = str(Path(__file__).resolve().parent.parent / "app.py")


@pytest.fixture
def world(tmp_path, monkeypatch):
    connection = build_store(tmp_path)
    use_model(monkeypatch, Model({"ITM1": 2.0, "ITM2": 1.0}))
    run_risk(connection, CONFIG)
    connection.commit()
    monkeypatch.setenv("DELI_DB", str(tmp_path / "test.db"))
    return connection


def start(world, name=None):
    """The page, signed in as `name` (or signed out)."""
    page = AppTest.from_file(APP, default_timeout=60)
    if name:
        page.session_state["user"] = authenticate(world, ACCESS, name, PASSWORD)
    return page.run()


def button(page, label):
    matches = [b for b in page.button if b.label == label]
    return matches[0] if matches else None


def labels(page):
    return [b.label for b in page.button]


def texts(page):
    out = []
    for group in (page.markdown, page.caption, page.warning, page.info, page.success, page.error):
        out += [element.value for element in group]
    return "\n".join(out)


def frames(page):
    return [element.value for element in page.dataframe]


def table(page):
    """The flags table (it has a Priority column)."""
    return next(frame for frame in frames(page) if "Priority" in frame.columns)


def overview_table(page):
    """The landing page's table of every lot."""
    return next(frame for frame in frames(page) if "Will sell (projected)" in frame.columns)


# ------------------------------------------------------------------ signed out
def test_a_signed_out_page_shows_only_the_sign_in_form(world):
    page = start(world)
    assert [t.label for t in page.text_input] == ["Username", "Password"]
    assert not page.tabs and not page.dataframe and not page.sidebar.button
    assert "Flags" not in texts(page)


def test_a_wrong_password_is_refused_and_nothing_opens(world):
    page = start(world)
    page.text_input[0].set_value("maria")
    page.text_input[1].set_value("not the password")
    button(page, "Sign in").click()
    page.run()
    assert [e.value for e in page.error] == ["Wrong username or password."]
    assert not page.tabs and "user" not in page.session_state


def test_an_account_assigned_elsewhere_is_refused(world):
    from src.access import add_user
    add_user(world, "other", "Other Store", PASSWORD, "manager", "store-002", "deli")
    page = start(world)
    page.text_input[0].set_value("other")
    page.text_input[1].set_value(PASSWORD)
    button(page, "Sign in").click()
    page.run()
    assert "not assigned" in page.error[0].value and not page.tabs


def test_a_correct_sign_in_opens_the_page(world):
    page = start(world)
    page.text_input[0].set_value("maria")
    page.text_input[1].set_value(PASSWORD)
    button(page, "Sign in").click()
    page.run()
    assert [t.label for t in page.tabs] == ["Overview", "Flags", "Notes and events", "Exceptions",
                                            "Action log", "Reports"]
    assert "Maria Lopez" in texts(page)


def test_an_account_made_inactive_is_signed_out_on_the_next_view(world):
    page = start(world, "maria")
    assert page.tabs
    world.execute("UPDATE app_user SET active = 0 WHERE username = 'maria'")
    world.commit()
    page.run()
    assert not page.tabs and page.error and "user" not in page.session_state


# ------------------------------------------------------------------ what the manager sees
def test_the_flag_table_lists_the_flags_by_priority_and_marks_the_estimates(world):
    page = start(world, "maria")
    frame = table(page)
    assert list(frame["Lot"]) == ["T1", "S1"] and list(frame["Priority"]) == [1, 2]
    assert list(frame.columns) == ["Priority", "Item", "Lot", "Expires in", "Unsold at expiry (projected)",
                                   "Reason", "Status", "Change", "Events"]
    assert "Expires in" in frame.columns and not [c for c in frame.columns if "tier" in c]
    assert frame["Unsold at expiry (projected)"][1].startswith("2.0 lb (0.0 to 4.0 lb)")
    assert frame["Reason"][1] == "Projected 2.0 lb of 12.0 lb unsold, over the 1.2 lb threshold."
    assert all(len(reason) <= 70 for reason in frame["Reason"])
    assert "estimates (tier 2 in the design report)" in texts(page) and "Run 1" in texts(page)


def test_the_run_header_names_the_run_and_says_the_dates_are_the_datas(world):
    page = start(world, "maria")
    text = texts(page)
    assert "data as of **2026-07-27**" in text and "not today's" in text
    assert "Model forecast (projected, tier 2)" in text and "No earlier run to compare with." in text


def test_the_mock_interpreter_label_is_visible_on_the_notes_tab(world):
    page = start(world, "maria")
    assert any(w.value.startswith("Mock interpreter") for w in page.warning)


def test_a_flags_basis_shows_all_four_items_with_their_tiers(world):
    page = start(world, "maria")
    text = texts(page)
    for heading in ("1. The lot", "2. The forecast", "3. Context used", "4. Stock allocation"):
        assert heading in text
    assert "recorded (tier 1)" in text and "projected (tier 2)" in text
    assert "oldest expiration first" in text


# ------------------------------------------------------------------ the landing page
def test_the_landing_page_lists_every_lot_soonest_first_with_what_will_sell_and_what_is_left(world):
    page = start(world, "maria")
    assert page.tabs[0].label == "Overview"
    frame = overview_table(page)
    assert list(frame["Lot"]) == ["T1", "S1", "S1B", "BASE2", "BASE"]
    assert list(frame["Expires"])[:2] == [f"{day(60)} (4 days)", f"{day(61)} (5 days)"]
    assert frame["Expires"][3] == "none recorded"
    assert list(frame["On hand (est.)"])[:3] == ["10.0 lb", "12.0 lb", "20.0 lb"]
    assert list(frame["Will sell (projected)"])[:2] == ["4.0 lb", "10.0 lb"]     # on hand less left over
    assert frame["Unsold at expiry (projected)"][0].startswith("6.0 lb (")
    assert frame["Unsold at expiry (projected)"][1].startswith("2.0 lb (0.0 to 4.0 lb)")
    assert frame["Status"][0] == "Flagged (priority 1)"
    assert frame["Status"][2] == "Not evaluated: beyond forecast window"
    assert frame["Will sell (projected)"][2] == "" and frame["Status"][4] == "Not evaluated: no expiration date"
    assert not [c for c in frame.columns if "tier" in c]
    assert "5 lots with stock: **2 flagged**, 3 not projected" in texts(page)


def test_the_overview_can_show_only_flagged_or_only_unflagged_lots(world):
    page = start(world, "maria")
    show = next(s for s in page.selectbox if s.label == "Show")
    show.select("Flagged only")
    page.run()
    assert list(overview_table(page)["Lot"]) == ["T1", "S1"]
    next(s for s in page.selectbox if s.label == "Show").select("Not flagged")
    page.run()
    assert list(overview_table(page)["Lot"]) == ["S1B", "BASE2", "BASE"]


def test_the_run_header_and_comparison_sit_above_the_tabs_and_apply_to_both_tables(world):
    page = start(world, "maria")
    assert [s.label for s in page.selectbox][0] == "Compare with"
    assert "Run 1" in texts(page) and "No earlier run to compare with." in texts(page)
    run_risk(world, CONFIG)
    world.commit()
    page.run()
    assert "Compared with run 1" in texts(page)
    assert list(overview_table(page)["Change"])[:2] == ["Unchanged (6.0 lb)", "Unchanged (2.0 lb)"]
    assert list(table(page)["Change"]) == ["Unchanged (6.0 lb)", "Unchanged (2.0 lb)"]


def test_staff_see_the_landing_page_too(world):
    page = start(world, "sam")
    assert list(overview_table(page)["Lot"])[:2] == ["T1", "S1"]


# ------------------------------------------------------------------ staff
def test_a_staff_user_reads_everything_and_has_no_controls(world):
    page = start(world, "sam")
    assert page.tabs and len(table(page)) == 2
    controls = {"Refresh forecasts", "Refresh now", "Mark reviewed", "Reopen", "Dismiss", "Record action",
                "Confirm", "Reject", "Confirm with changes", "Submit note", "Clear the selected day",
                "Mark resolved", "Try the pending notes again"}
    assert "Sign out" in labels(page) and not controls & set(labels(page))     # nothing that changes data
    assert not page.text_area and not page.sidebar.text_area
    assert "read-only" in texts(page)


# ------------------------------------------------------------------ refresh needs a second click
def test_a_refresh_asks_before_it_runs_and_cancel_runs_nothing(world):
    page = start(world, "maria")
    runs = lambda: one(world, "SELECT COUNT(*) FROM run")[0]
    assert runs() == 1
    button(page, "Refresh forecasts").click()
    page.run()
    assert runs() == 1                                         # the first click only asks
    assert any("usually takes under 20 seconds" in w.value for w in page.warning)
    assert "Refresh now" in labels(page) and "Cancel" in labels(page)
    button(page, "Cancel").click()
    page.run()
    assert runs() == 1 and "Refresh now" not in labels(page) and "Refresh forecasts" in labels(page)


def test_confirming_the_refresh_runs_the_engine_once_and_says_so(world):
    page = start(world, "maria")
    button(page, "Refresh forecasts").click()
    page.run()
    button(page, "Refresh now").click()
    page.run()
    assert one(world, "SELECT COUNT(*) FROM run")[0] == 2
    assert any(s.value.startswith("Refreshed: run 2") for s in page.success)
    assert "Refresh forecasts" in labels(page)                 # back to the plain button
    assert "Compared with run 1" in texts(page)


# ------------------------------------------------------------------ review through the page
def test_marking_a_flag_reviewed_goes_through_the_layer_and_shows_who(world):
    page = start(world, "maria")
    button(page, "Mark reviewed").click()
    page.run()
    assert one(world, "SELECT reviewer, decision FROM review") == ("maria", "reviewed")
    assert any("Marked reviewed" in s.value for s in page.success)
    assert "Status: reviewed" in texts(page) and "by maria" in texts(page)
    assert table(page)["Status"][0] == "reviewed"


def test_dismissing_without_a_reason_is_refused_with_a_message(world):
    page = start(world, "maria")
    button(page, "Dismiss").click()
    page.run()
    assert one(world, "SELECT COUNT(*) FROM review")[0] == 0
    assert any("reason is required" in e.value for e in page.error)
    page.text_input[0].set_value("Marked down by hand.")
    button(page, "Dismiss").click()
    page.run()
    assert one(world, "SELECT decision, reason FROM review") == ("dismissed", "Marked down by hand.")


def test_recording_an_action_stores_it_and_it_shows_in_the_log(world):
    page = start(world, "maria")
    page.text_input[1].set_value("Cut Monday's order by 6 lb.")
    button(page, "Record action").click()
    page.run()
    assert one(world, "SELECT kind, detail, recorded_by FROM flag_action") == (
        "order_reduced", "Cut Monday's order by 6 lb.", "maria")
    assert any("Action recorded" in s.value for s in page.success)


# ------------------------------------------------------------------ notes through the page
def test_a_submitted_note_is_read_and_can_be_confirmed(world):
    page = start(world, "maria")
    page.text_area[0].set_value("Home game Friday.")
    button(page, "Submit note").click()
    page.run()
    assert one(world, "SELECT note_id, status FROM note") == ("UI-1", "interpreted")
    assert any(i.value.startswith("UI-1:") for i in page.info)
    assert "Read by: Mock interpreter" in texts(page)
    button(page, "Confirm").click()
    page.run()
    assert one(world, "SELECT status, decided_by FROM event_candidate") == ("confirmed", "maria")
    assert any("reaches the forecast at the next refresh" in s.value for s in page.success)


# ------------------------------------------------------------------ the calendar
def day_button(page, n):
    """The calendar button for day number n of the as-of month (July 2026 is day(56) = July 27)."""
    return page.button(key=f"cal-{day(n).isoformat()}")


def click(page, key):
    page.button(key=key).click()
    return page.run()


def picked_text(page):
    return [t.label for t in page.text_area]


def test_the_notes_tab_shows_the_month_of_the_datas_today_with_markers_and_a_legend(world):
    confirm_event_in_store(world, 58, 59)                                # July 29 and 30, confirmed
    world.execute("INSERT INTO context_signal VALUES (?, 'holiday', 'Founders Day', 'test')", (str(day(60)),))
    world.commit()
    page = start(world, "maria")
    assert "July 2026" in "\n".join(m.value for m in page.markdown)
    assert day_button(page, 56).label == "[27]"                          # the data's today, in brackets
    assert day_button(page, 58).label == "29 \U0001F7E2" and day_button(page, 59).label == "30 \U0001F7E2"
    assert day_button(page, 60).label == "31 \u2605"                     # a holiday
    assert day_button(page, 57).label == "28"
    assert "a confirmed event" in texts(page) and "Click a day" in texts(page)


def test_an_event_waiting_for_a_decision_is_marked_differently_from_a_confirmed_one(world):
    confirm_event_in_store(world, 58)
    world.execute("UPDATE event_candidate SET status = 'proposed', decided_by = NULL, decided_at = NULL")
    world.commit()
    assert day_button(start(world, "maria"), 58).label == "29 \U0001F7E1"


def test_clicking_a_day_shows_what_is_on_it_and_its_tooltip_names_the_events(world):
    confirm_event_in_store(world, 58)
    world.commit()
    page = start(world, "maria")
    assert "Home game (confirmed)" in day_button(page, 58).help
    page = click(page, f"cal-{day(58).isoformat()}")
    text = texts(page)
    assert "Wed 2026-07-29" in text and "Home game, 2026-07-29" in text and "confirmed" in text
    assert "Big game." in text


def test_a_day_with_nothing_on_it_says_so(world):
    page = click(start(world, "maria"), f"cal-{day(57).isoformat()}")
    assert "Nothing is recorded for this day." in texts(page)


def test_a_second_click_on_a_later_day_selects_a_range_and_a_click_on_the_same_day_clears_it(world):
    page = start(world, "maria")
    page = click(page, f"cal-{day(58).isoformat()}")
    assert picked_text(page) == ["What is happening on 2026-07-29? You do not need to type the date."]
    page = click(page, f"cal-{day(60).isoformat()}")
    assert picked_text(page) == ["What is happening on 2026-07-29 to 2026-07-31? You do not need to type the date."]
    page = click(page, f"cal-{day(60).isoformat()}")                    # a range exists: this starts again
    assert picked_text(page)[0].startswith("What is happening on 2026-07-31?")
    page = click(page, f"cal-{day(60).isoformat()}")                    # the same single day clears it
    assert picked_text(page) == ["Write a note about something that could change sales (a game, a storm, a promotion)"]


def test_an_earlier_day_after_one_is_picked_starts_the_selection_again(world):
    page = click(start(world, "maria"), f"cal-{day(60).isoformat()}")
    page = click(page, f"cal-{day(58).isoformat()}")
    assert picked_text(page)[0].startswith("What is happening on 2026-07-29?")
    assert "to" not in picked_text(page)[0].split("on ")[1].split("?")[0]


def test_a_note_for_a_picked_day_needs_no_typed_date_and_becomes_an_event_on_that_day(world):
    page = click(start(world, "maria"), f"cal-{day(58).isoformat()}")
    page.text_area[0].set_value("Home game.")
    button(page, "Submit note").click()
    page.run()
    assert one(world, "SELECT note_text FROM note") == ("Home game. (event date: 2026-07-29)",)
    assert one(world, "SELECT start_date, end_date, status FROM event_candidate") == (
        "2026-07-29", "2026-07-29", "proposed")
    assert any(i.value.startswith("UI-1:") for i in page.info)
    assert day_button(page, 58).label == "29 \U0001F7E1"                 # the new event waits for a decision


def test_a_range_of_days_becomes_one_event_covering_them(world):
    page = click(start(world, "maria"), f"cal-{day(58).isoformat()}")
    page = click(page, f"cal-{day(60).isoformat()}")
    page.text_area[0].set_value("Town festival.")
    button(page, "Submit note").click()
    page.run()
    assert one(world, "SELECT start_date, end_date FROM event_candidate") == ("2026-07-29", "2026-07-31")
    assert [day_button(page, n).label for n in (58, 59, 60)] == ["29 \U0001F7E1", "30 \U0001F7E1", "31 \U0001F7E1"]


def test_a_day_outside_the_allowed_window_cannot_be_submitted(world):
    page = start(world, "maria")
    page = click(page, "cal-next")                                       # August 2026
    page = click(page, "cal-2026-08-11")                                 # 15 days after the data's today
    assert any("An event can be entered from 2026-07-26 to 2026-08-10." in i.value for i in page.info)
    assert button(page, "Submit note").disabled
    page = click(page, "cal-2026-08-10")                                 # the last allowed day
    assert not button(page, "Submit note").disabled


def test_the_calendar_moves_between_months_and_jumps_back_to_the_datas_today(world):
    page = start(world, "maria")
    page = click(page, "cal-next")
    assert "August 2026" in "\n".join(m.value for m in page.markdown)
    page = click(page, "cal-next")
    assert "September 2026" in "\n".join(m.value for m in page.markdown)
    page = click(page, "cal-prev")
    page = click(page, "cal-prev")
    page = click(page, "cal-prev")
    assert "June 2026" in "\n".join(m.value for m in page.markdown)
    page = click(page, "cal-today")
    assert "July 2026" in "\n".join(m.value for m in page.markdown)
    assert picked_text(page)[0].startswith("What is happening on 2026-07-27?")


def test_the_year_rolls_over_in_both_directions(world):
    page = start(world, "maria")
    for _ in range(6):
        page = click(page, "cal-next")                                   # July to January
    assert "January 2027" in "\n".join(m.value for m in page.markdown)
    page = click(page, "cal-prev")
    assert "December 2026" in "\n".join(m.value for m in page.markdown)


def test_staff_can_look_at_days_but_have_no_form(world):
    confirm_event_in_store(world, 58)
    world.commit()
    page = start(world, "sam")
    assert day_button(page, 58).label == "29 \U0001F7E2"
    page = click(page, f"cal-{day(58).isoformat()}")
    assert "Home game, 2026-07-29" in texts(page)
    assert not page.text_area and button(page, "Submit note") is None
    assert "read-only" in texts(page)


def test_a_refused_note_for_a_picked_day_is_explained_and_saves_nothing(world):
    page = click(start(world, "maria"), f"cal-{day(58).isoformat()}")
    button(page, "Submit note").click()                                  # no text
    page.run()
    assert one(world, "SELECT COUNT(*) FROM note")[0] == 0
    assert any("note is required" in e.value for e in page.error)


# ------------------------------------------------------------------ exceptions and the log
def test_the_exceptions_tab_lists_the_queue_and_a_manager_can_resolve_one(world):
    page = start(world, "maria")
    exceptions = page.dataframe[-1].value
    assert list(exceptions["Type"]) == ["missing_expiration"] and list(exceptions["Record"]) == ["L9"]
    button(page, "Mark resolved").click()
    page.run()                                                  # no note yet: refused, nothing changes
    assert one(world, "SELECT status FROM exception")[0] == "open"
    assert any("note is required" in e.value for e in page.error)
    [t for t in page.text_input if t.label == "What was done (required)"][0].set_value("Supplier called.")
    button(page, "Mark resolved").click()
    page.run()
    assert one(world, "SELECT status, resolved_by FROM exception") == ("resolved", "maria")


def test_staff_see_the_exceptions_but_cannot_resolve_them(world):
    page = start(world, "sam")
    assert list(page.dataframe[-1].value["Record"]) == ["L9"]
    assert button(page, "Mark resolved") is None
    assert not [t for t in page.text_input if t.label == "What was done (required)"]


def test_a_review_shows_in_the_action_log_tab(world):
    page = start(world, "maria")
    button(page, "Mark reviewed").click()
    page.run()
    log = page.dataframe[-1].value
    assert list(log["Who"]) == ["maria"] and list(log["What"]) == ["reviewed"]
    assert list(log["Lot"]) == ["T1"]


# ------------------------------------------------------------------ 25 flags on one screen (E12)
@pytest.fixture(scope="module")
def busy_store(tmp_path_factory):
    """A generated store large enough to flag 25 or more lots, run with the real model."""
    from src.access import add_user
    from src.db import connect
    from src.generate_data import generate
    from src.ingest import load_all
    from src.interpreter import MockInterpreter, interpret_pending
    from src.notes import confirm_all_synthetic
    folder = tmp_path_factory.mktemp("busy")
    generate(folder / "feeds", n_items=120, weeks=26, seed=42)
    db_path = folder / "deli.db"
    load_all(folder / "feeds", db_path)
    connection = connect(db_path)
    interpret_pending(connection, MockInterpreter(), CONFIG)
    confirm_all_synthetic(connection)
    add_user(connection, "maria", "Maria Lopez", PASSWORD, "manager", "store-001", "deli")
    run_risk(connection, CONFIG)
    connection.commit()
    return connection, db_path


def test_25_flags_are_one_list_each_with_a_reason_of_two_sentences_or_fewer(busy_store, monkeypatch):
    import re
    connection, db_path = busy_store
    monkeypatch.setenv("DELI_DB", str(db_path))
    page = start(connection, "maria")
    assert len(page.dataframe) >= 2                              # the flag table, then the forecast table
    frame = table(page)
    assert len(frame) >= 25, len(frame)
    days = [int(text.split()[0]) for text in frame["Expires in"]]
    assert days == sorted(days)                                  # one list, soonest first
    for reason in frame["Reason"]:
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", reason.strip()) if s]
        assert len(sentences) == 1 and len(reason) <= 70, reason
    assert not page.exception
