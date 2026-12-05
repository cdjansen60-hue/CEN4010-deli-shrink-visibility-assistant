"""E6 on generated notes. The mock scores 100% because it follows the generator's wordings; these
tests check that the scoring itself works: it must also be able to fail."""
import pytest

from scripts.eval_interpreter import (ACCURACY_TARGET, VALID_TARGET, evaluate, format_report,
                                      load_notes_and_truth)
from src.generate_data import generate
from src.interpreter import MockInterpreter, ServiceUnavailable
from src.notes import NO_EVENT
from tests.risk_data import CONFIG


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    folder = tmp_path_factory.mktemp("e6")
    generate(folder, n_items=40, weeks=26, seed=42)
    return load_notes_and_truth(folder)


class Fixed:
    version = "fixed-1"

    def __init__(self, answer):
        self.answer = answer

    def interpret(self, note_text, today):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_the_mock_scores_every_generated_note_and_meets_both_targets(data):
    notes, truth = data
    metrics = evaluate(notes, truth, MockInterpreter(), CONFIG)
    assert metrics["notes"] >= 30                               # E6 needs at least 30
    assert metrics["event_notes"] == 21 and metrics["no_event_notes"] == 15
    assert metrics["valid_after_retry"] >= VALID_TARGET
    assert metrics["type_accuracy"] >= ACCURACY_TARGET
    assert metrics["mistakes"] == []
    assert metrics["date_accuracy"] == 1.0


def test_an_interpreter_that_calls_everything_no_event_scores_below_the_accuracy_target(data):
    notes, truth = data
    always_no = Fixed({"event_type": NO_EVENT, "rationale": "Nothing to see."})
    metrics = evaluate(notes, truth, always_no, CONFIG)
    assert metrics["valid_after_retry"] == 1.0                  # valid, but wrong
    assert metrics["no_event_accuracy"] == 1.0 and metrics["event_accuracy"] == 0.0
    assert metrics["type_accuracy"] == pytest.approx(15 / 36)
    assert metrics["type_accuracy"] < ACCURACY_TARGET
    assert len(metrics["mistakes"]) == 21
    assert "BELOW" in format_report(metrics, "fixed-1", is_mock=False)


def test_answers_with_dates_outside_the_window_count_as_invalid_not_just_wrong(data):
    notes, truth = data
    always_game = Fixed(dict(event_type="home_game", start_date="2026-06-01", end_date="2026-06-01",
                             direction="higher", magnitude="moderate", rationale="A game."))
    # The date is outside nearly every note's window, so nearly every answer fails the contract.
    metrics = evaluate(notes, truth, always_game, CONFIG)
    assert metrics["valid_after_retry"] < VALID_TARGET


def test_an_interpreter_whose_answers_are_not_valid_scores_zero_on_validity(data):
    notes, truth = data
    metrics = evaluate(notes, truth, Fixed({"event_type": "concert"}), CONFIG)
    assert metrics["valid_first_attempt"] == metrics["valid_after_retry"] == 0.0
    assert metrics["type_accuracy"] == 0.0
    assert "BELOW" in format_report(metrics, "fixed-1", is_mock=False)


def test_notes_the_service_could_not_answer_are_counted_and_scored_wrong(data):
    notes, truth = data
    metrics = evaluate(notes, truth, Fixed(ServiceUnavailable("down")), CONFIG)
    assert metrics["unavailable"] == len(notes) and metrics["type_accuracy"] == 0.0
    assert "service unavailable for 36 notes" in format_report(metrics, "fixed-1", is_mock=False)


def test_the_report_names_the_interpreter_and_warns_when_it_is_the_mock(data):
    notes, truth = data
    metrics = evaluate(notes, truth, MockInterpreter(), CONFIG)
    mock_report = format_report(metrics, "Mock interpreter", is_mock=True)
    assert "interpreter: Mock interpreter" in mock_report
    assert "do not measure the real interpreter" in mock_report
    assert "meets the 95% target" in mock_report and "meets the 85% target" in mock_report
    real_report = format_report(metrics, "claude-opus-5-5", is_mock=False)
    assert "interpreter: claude-opus-5-5" in real_report and "do not measure" not in real_report
