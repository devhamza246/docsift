"""The line the home server reads to tell Hamza that a paid service refuses us (homelab docs/app-alerts.md)."""

import pytest

from app.service_status import report, state_of

CREDIT = "Your credit balance is too low to access the Anthropic API."
LIMIT = "You have reached your specified API usage limits."


@pytest.mark.parametrize("status,message,state", [
    (401, "invalid x-api-key", "key"),
    (403, "", "key"),
    (402, "", "credit"),
    (400, CREDIT, "credit"),
    (400, LIMIT, "credit"),
    (404, "model: claude-x", "model"),
    # These pass by themselves, or are our own bug: nobody can act on an alert.
    (400, "messages: too long", None),
    (429, "rate limit", None),
    (500, "", None),
    (529, "Overloaded", None),
    (None, "", None),
])
def test_state_of(status, message, state):
    assert state_of(status, message) == state


def test_report_writes_exactly_one_fixed_line(capfd):
    report("claude", "key")
    assert capfd.readouterr().err == 'HOMELAB_ALERT {"service": "claude", "state": "key"}\n'


def test_report_says_nothing_without_a_state(capfd):
    report("claude", None)
    assert capfd.readouterr().err == ""
