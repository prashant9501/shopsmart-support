"""API tests through FastAPI's TestClient (fake models, temporary databases)."""

import pytest
from fastapi.testclient import TestClient

from backend.main import create_api_app

MANAGER_HEADERS = {"X-Manager-Token": "test-manager-token"}


@pytest.fixture
def api_client(build_fake_runtime):
    def runtime_builder():
        runtime = build_fake_runtime()
        runtime["policy_chunks"] = 5
        return runtime
    test_app = create_api_app(runtime_builder=runtime_builder, manager_token="test-manager-token")
    with TestClient(test_app) as client:
        yield client


def test_health(api_client):
    response = api_client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["support_db_ok"] is True


def test_unknown_customer_is_404(api_client):
    assert api_client.get("/api/v1/customers/CUST-9999").status_code == 404
    assert api_client.post("/api/v1/sessions", json={"customer_id": "CUST-9999"}).status_code == 404


def test_full_hitl_flow_over_http(api_client):
    session = api_client.post("/api/v1/sessions", json={"customer_id": "CUST-0010", "thread_id": "chat-1"}).json()
    assert session["tier"] == "platinum"

    # Starting the same thread again (a resumed chat) is idempotent
    again = api_client.post("/api/v1/sessions", json={"customer_id": "CUST-0010", "thread_id": "chat-1"})
    assert again.status_code == 200

    message = api_client.post("/api/v1/sessions/chat-1/messages", json={"text": "Where is my order ORD-00073?"}).json()
    assert message["status"] == "pending_review"

    assert api_client.post("/api/v1/sessions/chat-1/messages", json={"text": "hello?"}).status_code == 409
    assert api_client.get("/api/v1/escalations").status_code == 401            # no token

    queue = api_client.get("/api/v1/escalations", headers=MANAGER_HEADERS).json()
    assert queue[0]["thread_id"] == "chat-1"
    detail = api_client.get("/api/v1/escalations/chat-1", headers=MANAGER_HEADERS).json()
    assert detail["payload"]["action"] == "escalation_review"

    resumed = api_client.post(
        "/api/v1/escalations/chat-1/resume", headers=MANAGER_HEADERS,
        json={"manager_notes": "Give priority shipping at no cost."},
    ).json()
    assert resumed["status"] == "resolved"

    status = api_client.get("/api/v1/sessions/chat-1/status").json()
    assert status["status"] == "answered" and "priority shipping" in status["reply"]

    turns = api_client.get("/api/v1/sessions/chat-1/messages").json()
    assert [turn["role"] for turn in turns] == ["customer", "assistant", "assistant"]


def test_thread_cannot_be_taken_by_another_customer(api_client):
    api_client.post("/api/v1/sessions", json={"customer_id": "CUST-0001", "thread_id": "chat-2"})
    response = api_client.post("/api/v1/sessions", json={"customer_id": "CUST-0002", "thread_id": "chat-2"})
    assert response.status_code == 404
