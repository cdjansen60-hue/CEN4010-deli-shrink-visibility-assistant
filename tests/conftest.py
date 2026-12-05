"""Test-wide safety: no test may call the real Anthropic API.

The key is removed from the environment, and building a real client fails. A test that needs
a client passes a fake one in; a test that needs the factory replaces it for that test.
"""
import anthropic
import pytest


@pytest.fixture(autouse=True)
def no_real_api_calls(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to build a real Anthropic client")
    monkeypatch.setattr(anthropic, "Anthropic", refuse)
