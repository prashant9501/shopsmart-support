"""Role check in the manager console (frontend/manager_app.py).

Chainlit accepts any login token with a valid signature. When the customer app
and the manager console sign with the same CHAINLIT_AUTH_SECRET, a customer's
token is accepted by the manager console too, so the console itself must
check who is logged in before it touches the escalation queue.

No Chainlit server is started: the handlers are called directly, with the
Chainlit session, messages and backend calls replaced by small fakes.
"""

import asyncio
import importlib
import sys
from pathlib import Path

import chainlit as chainlit_module
import pytest

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
TEST_MANAGER_PASSWORD = "test-manager-password"
FRONTEND_MODULE_NAMES = ("manager_app", "api_client", "frontend_config")


@pytest.fixture
def manager_app(monkeypatch):
    """Import frontend/manager_app.py with test secrets (no .env needed)."""
    monkeypatch.setenv("MANAGER_PASSWORD", TEST_MANAGER_PASSWORD)
    monkeypatch.setenv("MANAGER_TOKEN", "test-manager-token")
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "test-chainlit-secret")
    # The Chainlit apps import their siblings as top-level modules (api_client, frontend_config).
    monkeypatch.syspath_prepend(str(FRONTEND_DIR))
    for module_name in FRONTEND_MODULE_NAMES:
        sys.modules.pop(module_name, None)
    yield importlib.import_module("manager_app")
    for module_name in FRONTEND_MODULE_NAMES:
        sys.modules.pop(module_name, None)


def make_customer_user():
    """The user object the customer app creates for platinum customer CUST-0010."""
    return chainlit_module.User(
        identifier="CUST-0010",
        metadata={"role": "customer", "first_name": "Mary", "tier": "platinum"},
    )


# ------------------------------------------------------------
# is_manager_user: who counts as the manager
# ------------------------------------------------------------
def test_real_manager_login_passes_the_role_check(manager_app):
    manager_user = asyncio.run(manager_app.authenticate_manager("manager", TEST_MANAGER_PASSWORD))
    assert manager_user is not None
    assert manager_app.is_manager_user(manager_user) is True


def test_wrong_manager_password_is_refused(manager_app):
    assert asyncio.run(manager_app.authenticate_manager("manager", "wrong-password")) is None


@pytest.mark.parametrize(
    "identifier, metadata",
    [
        ("CUST-0010", {"role": "customer", "tier": "platinum"}),   # a real customer token
        ("manager", {"role": "customer"}),                         # right name, wrong role
        ("CUST-0001", {"role": "manager"}),                        # right role, wrong name
        ("manager", {}),                                           # no role at all
    ],
)
def test_non_manager_users_fail_the_role_check(manager_app, identifier, metadata):
    candidate_user = chainlit_module.User(identifier=identifier, metadata=metadata)
    assert manager_app.is_manager_user(candidate_user) is False


def test_missing_user_fails_the_role_check(manager_app):
    assert manager_app.is_manager_user(None) is False


# ------------------------------------------------------------
# Every entry point stops for a customer before reaching the queue
# ------------------------------------------------------------
class RecordingMessage:
    """Stand-in for cl.Message that records what would be sent to the browser."""

    sent_contents: list[str] = []

    def __init__(self, content="", actions=None):
        self.content = content

    async def send(self):
        """Record the message instead of sending it over a WebSocket."""
        RecordingMessage.sent_contents.append(self.content)
        return self


@pytest.fixture
def fake_chainlit_session(monkeypatch, manager_app):
    """Fake the Chainlit session; fail the test if the queue or the backend is reached."""
    session_state = {"user": None}
    RecordingMessage.sent_contents = []
    backend_calls = []

    monkeypatch.setattr(manager_app.cl.user_session, "get", lambda key, default=None: session_state.get(key, default))
    monkeypatch.setattr(manager_app.cl, "Message", RecordingMessage)

    async def record_queue_call():
        """Stand-in for show_pending_queue()."""
        backend_calls.append("show_pending_queue")

    async def record_fetch_call(thread_id, manager_token):
        """Stand-in for api_client.fetch_escalation()."""
        backend_calls.append(f"fetch_escalation:{thread_id}")
        return {}

    monkeypatch.setattr(manager_app, "show_pending_queue", record_queue_call)
    monkeypatch.setattr(manager_app.api_client, "fetch_escalation", record_fetch_call)
    return session_state, backend_calls


def run_every_entry_point(manager_app):
    """Call the four Chainlit handlers the way Chainlit would."""
    review_action = chainlit_module.Action(name="review_ticket", payload={"thread_id": "thread-123"}, label="Review")
    refresh_action = chainlit_module.Action(name="refresh_queue", payload={}, label="Refresh queue")
    asyncio.run(manager_app.start_console())
    asyncio.run(manager_app.handle_manager_message(RecordingMessage(content="hello")))
    asyncio.run(manager_app.refresh_queue(refresh_action))
    asyncio.run(manager_app.review_ticket(review_action))


def test_customer_session_is_denied_everywhere(manager_app, fake_chainlit_session):
    session_state, backend_calls = fake_chainlit_session
    session_state["user"] = make_customer_user()

    run_every_entry_point(manager_app)

    assert backend_calls == []   # the queue and the ticket were never touched
    assert RecordingMessage.sent_contents == [manager_app.ACCESS_DENIED_MESSAGE] * 4


def test_manager_session_reaches_the_queue(manager_app, fake_chainlit_session):
    session_state, backend_calls = fake_chainlit_session
    session_state["user"] = asyncio.run(manager_app.authenticate_manager("manager", TEST_MANAGER_PASSWORD))

    asyncio.run(manager_app.start_console())
    asyncio.run(manager_app.refresh_queue(chainlit_module.Action(name="refresh_queue", payload={}, label="Refresh")))

    assert backend_calls == ["show_pending_queue", "show_pending_queue"]
    assert manager_app.ACCESS_DENIED_MESSAGE not in RecordingMessage.sent_contents
