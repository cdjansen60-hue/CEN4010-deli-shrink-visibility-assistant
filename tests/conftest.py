"""Test-wide safety: no test may call the real Anthropic API.

The key is removed from the environment, .env files are not read, and building a real client fails. A test that needs
a client passes a fake one in; a test that needs the factory replaces it for that test.
"""
import anthropic
import dotenv.main
import pytest


@pytest.fixture(autouse=True)
def no_real_api_calls(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # The dashboard and the commands load a .env file when they start, which would put a developer's
    # real key back into the environment during a test. Tests never read .env.
    # Pointing the search at nothing covers every module, including those that imported
    # load_dotenv before this ran.
    monkeypatch.setattr(dotenv.main, "find_dotenv", lambda *args, **kwargs: "")

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to build a real Anthropic client")
    monkeypatch.setattr(anthropic, "Anthropic", refuse)
