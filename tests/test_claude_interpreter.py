"""The Claude interpreter, with no network: a fake client records the request and returns scripted
replies. These tests check what is sent (only the fixed instructions, today's date and the note),
how replies and errors are read, and the choice between Claude and the mock."""
import dataclasses
import datetime as dt
import json

import anthropic
import httpx2 as httpx
import pytest

import scripts.eval_interpreter as eval_script
import src.interpreter as interpreter_module
from src.db import connect, initialize
from src.interpreter import (ANSWER_SCHEMA, ClaudeInterpreter, MockInterpreter, ServiceUnavailable,
                             build_system_prompt, interpret_note, interpret_pending,
                             make_interpreter)
from src.notes import EVENT_TYPES, NO_EVENT, InvalidInterpretation
from tests.risk_data import CONFIG

MONDAY = dt.date(2026, 11, 16)
NOTE = "Home football game Friday night, expect a crowd."
ANSWER = dict(event_type="home_game", start_date="2026-11-20", end_date="2026-11-20",
              direction="higher", magnitude="moderate", rationale="A home game draws a crowd.")


class Block:
    def __init__(self, type, text=None):
        self.type, self.text = type, text


class Reply:
    def __init__(self, content, stop_reason="end_turn"):
        self.content, self.stop_reason = content, stop_reason


def answer_reply(data=ANSWER, stop_reason="end_turn"):
    return Reply([Block("text", json.dumps(data))], stop_reason)


class FakeClient:
    """Stands in for anthropic.Anthropic(): records each request, returns scripted replies."""
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.messages = self

    def create(self, **request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def interpreter_with(*replies):
    client = FakeClient(*replies)
    return ClaudeInterpreter(CONFIG, client=client), client


def http_error(kind, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return kind("an error", response=httpx.Response(status, request=request), body=None)


# -------------------------------------------------------------- what is sent (NFR-6)
def test_the_request_holds_only_the_fixed_instructions_the_date_and_the_note():
    interpreter, client = interpreter_with(answer_reply())
    interpreter.interpret(NOTE, MONDAY)
    (request,) = client.requests
    assert set(request) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert request["model"] == "claude-opus-5-5"
    assert request["messages"] == [{"role": "user", "content":
                                    f"Today's date: 2026-11-16 (Monday)\nNote: {NOTE}"}]
    assert request["system"] == build_system_prompt(CONFIG)
    assert NOTE not in request["system"] and "2026" not in request["system"]
    for forbidden in ("tools", "tool_choice", "thinking", "temperature", "top_p", "metadata"):
        assert forbidden not in request


def test_the_answer_is_constrained_by_a_json_schema_and_effort_is_low():
    interpreter, client = interpreter_with(answer_reply())
    interpreter.interpret(NOTE, MONDAY)
    output_config = client.requests[0]["output_config"]
    assert output_config["effort"] == "low"
    assert output_config["format"] == {"type": "json_schema", "schema": ANSWER_SCHEMA}
    assert ANSWER_SCHEMA["additionalProperties"] is False
    assert set(ANSWER_SCHEMA["required"]) == set(ANSWER_SCHEMA["properties"])
    assert ANSWER_SCHEMA["properties"]["event_type"]["enum"] == [*EVENT_TYPES, NO_EVENT]


def test_the_model_and_the_limits_in_the_instructions_come_from_the_config():
    custom = dataclasses.replace(CONFIG, interpreter_model="claude-haiku-5-5",
                                 event_window_ahead_days=7, event_window_back_days=2,
                                 rationale_max_chars=120)
    client = FakeClient(answer_reply())
    interpreter = ClaudeInterpreter(custom, client=client)
    interpreter.interpret(NOTE, MONDAY)
    assert client.requests[0]["model"] == "claude-haiku-5-5"
    prompt = client.requests[0]["system"]
    assert "2 day(s) before today and 7 days after today" in prompt
    assert "at most 120 characters" in prompt
    assert (interpreter.version, interpreter.label()) == ("claude-haiku-5-5", "claude-haiku-5-5")
    for event_type in (*EVENT_TYPES, NO_EVENT):
        assert event_type in prompt


def test_the_date_line_gives_the_weekday_of_the_date_it_was_given():
    interpreter, client = interpreter_with(answer_reply())
    interpreter.interpret(NOTE, dt.date(2026, 11, 22))
    assert "Today's date: 2026-11-22 (Sunday)" in client.requests[0]["messages"][0]["content"]


# --------------------------------------------------------------- reading the reply
def test_a_valid_reply_is_returned_and_passes_the_contract():
    interpreter, _ = interpreter_with(answer_reply())
    outcome = interpret_note(interpreter, NOTE, MONDAY, CONFIG)
    assert outcome.interpretation.event_type == "home_game" and outcome.attempts == 1


def test_a_no_event_reply_is_accepted():
    reply = answer_reply(dict(event_type="no_event", start_date="", end_date="",
                              direction="none", magnitude="none", rationale="Not an event."))
    outcome = interpret_note(interpreter_with(reply)[0], "Back door sticky.", MONDAY, CONFIG)
    assert outcome.interpretation.event_type == NO_EVENT


@pytest.mark.parametrize("reply, reason", [
    (Reply([], "refusal"), "declined"),
    (Reply([Block("text", "{}")], "max_tokens"), "cut off"),
    (Reply([Block("thinking")], "end_turn"), "no text"),
    (Reply([], "end_turn"), "no text"),
    (Reply([Block("text", "Sure! Here is the answer")], "end_turn"), "not valid JSON"),
])
def test_a_reply_that_cannot_be_used_is_invalid_output(reply, reason):
    interpreter, _ = interpreter_with(reply)
    with pytest.raises(InvalidInterpretation, match=reason):
        interpreter.interpret(NOTE, MONDAY)


def test_a_reply_that_is_json_but_breaks_the_contract_gets_one_retry_then_fails():
    interpreter, client = interpreter_with(answer_reply(dict(ANSWER, magnitude="huge")),
                                           answer_reply(["not", "an", "object"]))
    outcome = interpret_note(interpreter, NOTE, MONDAY, CONFIG)
    assert outcome.interpretation is None and len(client.requests) == 2
    assert "not a JSON object" in outcome.reason


def test_a_bad_first_reply_followed_by_a_good_one_is_used():
    interpreter, client = interpreter_with(Reply([], "refusal"), answer_reply())
    outcome = interpret_note(interpreter, NOTE, MONDAY, CONFIG)
    assert outcome.interpretation is not None and outcome.attempts == 2


# ------------------------------------------------------------- service errors
@pytest.mark.parametrize("error, text", [
    (http_error(anthropic.RateLimitError, 429), "429"),
    (http_error(anthropic.InternalServerError, 500), "500"),
    (http_error(anthropic.AuthenticationError, 401), "401"),
    (http_error(anthropic.NotFoundError, 404), "404"),
    (anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com")),
     "could not reach"),
    (anthropic.APITimeoutError(request=httpx.Request("POST", "https://api.anthropic.com")),
     "could not reach"),
])
def test_an_api_or_network_error_means_the_service_is_unavailable_not_that_the_answer_was_invalid(
        error, text):
    interpreter, client = interpreter_with(error, answer_reply())
    outcome = interpret_note(interpreter, NOTE, MONDAY, CONFIG)
    assert outcome.interpretation is None and text in outcome.unavailable
    assert len(client.requests) == 1                      # not retried as if it were invalid


def test_a_service_error_is_raised_as_service_unavailable():
    interpreter, _ = interpreter_with(http_error(anthropic.RateLimitError, 429))
    with pytest.raises(ServiceUnavailable, match="API error 429"):
        interpreter.interpret(NOTE, MONDAY)


# --------------------------------------------------- through the pending-notes loop
def make_db(tmp_path):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO note (note_id, note_date, note_text, source_file_id) "
                           "VALUES ('N1', '2026-11-16', ?, 1)", (NOTE,))
    return connection


def test_a_candidate_proposed_by_claude_records_the_model_as_its_interpreter(tmp_path):
    connection = make_db(tmp_path)
    interpreter, _ = interpreter_with(answer_reply())
    assert interpret_pending(connection, interpreter, CONFIG)["interpreted"] == 1
    assert connection.execute("SELECT interpreter_version, status FROM event_candidate").fetchall() == [
        ("claude-opus-5-5", "proposed")]


def test_an_unavailable_service_leaves_the_note_pending_with_an_exception(tmp_path):
    connection = make_db(tmp_path)
    interpreter, _ = interpreter_with(http_error(anthropic.InternalServerError, 500))
    assert interpret_pending(connection, interpreter, CONFIG)["unavailable"] == 1
    assert connection.execute("SELECT status FROM note").fetchall() == [("pending",)]
    assert connection.execute("SELECT type, record_ref FROM exception").fetchall() == [
        ("interpreter_unavailable", "N1")]


# ----------------------------------------------------- Claude or the mock
def test_without_a_key_the_mock_is_used_and_is_labeled():
    for environ in ({}, {"ANTHROPIC_API_KEY": ""}, {"ANTHROPIC_API_KEY": "   "}):
        interpreter = make_interpreter(CONFIG, environ)
        assert isinstance(interpreter, MockInterpreter)
        assert interpreter.label() == "Mock interpreter"


def test_with_a_key_claude_is_used_and_labeled_with_the_model(monkeypatch):
    built = []
    monkeypatch.setattr(anthropic, "Anthropic", lambda *args, **kwargs: built.append(1) or FakeClient())
    interpreter = make_interpreter(CONFIG, {"ANTHROPIC_API_KEY": "sk-test"})
    assert isinstance(interpreter, ClaudeInterpreter) and built == [1]
    assert interpreter.label() == "claude-opus-5-5"


def test_the_test_suite_cannot_build_a_real_client():
    with pytest.raises(AssertionError, match="real Anthropic client"):
        anthropic.Anthropic()
    with pytest.raises(AssertionError, match="real Anthropic client"):
        ClaudeInterpreter(CONFIG)


# ---------------------------------------------------------------- the commands
def test_the_command_with_no_key_uses_the_mock_and_says_so(tmp_path, monkeypatch, capsys):
    connection = make_db(tmp_path)
    connection.close()
    monkeypatch.setattr(interpreter_module, "load_dotenv", lambda: None)     # never read a real .env
    monkeypatch.setattr("sys.argv", ["interpreter", "--db", str(tmp_path / "test.db")])
    interpreter_module.main()
    output = capsys.readouterr().out
    assert "Interpreter: Mock interpreter (no ANTHROPIC_API_KEY set)" in output
    assert "1 interpreted" in output and "Events awaiting a manager's decision: 1" in output
    assert "synthetic" not in output


def test_the_command_confirms_synthetic_history_only_when_asked(tmp_path, monkeypatch, capsys):
    connection = make_db(tmp_path)
    connection.close()
    monkeypatch.setattr(interpreter_module, "load_dotenv", lambda: None)
    monkeypatch.setattr("sys.argv", ["interpreter", "--db", str(tmp_path / "test.db"),
                                     "--confirm-synthetic"])
    interpreter_module.main()
    output = capsys.readouterr().out
    assert "Confirmed 1 events as 'synthetic backfill'" in output
    assert "Events awaiting a manager's decision: 0" in output
    rows = connect(tmp_path / "test.db").execute(
        "SELECT status, decided_by FROM event_candidate").fetchall()
    assert rows == [("confirmed", "synthetic backfill")]


def test_the_evaluation_script_refuses_to_use_the_api_without_a_key(monkeypatch, tmp_path):
    monkeypatch.setattr(eval_script, "load_dotenv", lambda: None)
    monkeypatch.setattr("sys.argv", ["eval", "--data", str(tmp_path), "--real"])
    monkeypatch.setattr(eval_script, "load_notes_and_truth", lambda data: ([], {}))
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        eval_script.main()


def test_the_prompt_tells_the_model_to_use_an_explicit_date_exactly():
    prompt = build_system_prompt(CONFIG)
    assert "YYYY-MM-DD" in prompt and "use exactly that date" in prompt
    assert "the day the manager chose" in prompt
    assert "2026" not in prompt                                 # still no store data in the prompt


def test_tests_never_read_a_dotenv_file(tmp_path, monkeypatch):
    # A developer's .env (even one folder up) must not put a real key into a test.
    import os
    from dotenv import load_dotenv
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-not-real\n")
    monkeypatch.chdir(tmp_path)
    load_dotenv()
    assert "ANTHROPIC_API_KEY" not in os.environ
