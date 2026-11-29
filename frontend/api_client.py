"""
HTTP calls from the Chainlit apps to the FastAPI backend (shared by both apps).

Every function is async and returns plain dictionaries. Backend errors are raised
as BackendError with the HTTP status code and the backend's message.
"""

import httpx

from frontend_config import load_frontend_settings


class BackendError(Exception):
    """The backend answered with an error status (or could not be reached)."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


async def call_backend(method: str, path: str, json_body: dict | None = None, headers: dict | None = None):
    frontend_settings = load_frontend_settings()
    request_url = frontend_settings["backend_url"].rstrip("/") + path
    try:
        async with httpx.AsyncClient(timeout=frontend_settings["request_timeout_seconds"]) as http_client:
            response = await http_client.request(method, request_url, json=json_body, headers=headers)
    except httpx.HTTPError as error:
        raise BackendError(503, f"Backend not reachable at {request_url}: {type(error).__name__}") from error

    if response.status_code >= 400:
        try:
            detail = response.json().get("detail", response.text)
        except ValueError:
            detail = response.text
        raise BackendError(response.status_code, str(detail))
    return response.json()


# ------------------------------------------------------------
# Customer app
# ------------------------------------------------------------
async def fetch_customer(customer_id: str) -> dict | None:
    """Customer summary, or None if the customer_id is unknown."""
    try:
        return await call_backend("GET", f"/customers/{customer_id}")
    except BackendError as error:
        if error.status_code == 404:
            return None
        raise


async def start_session(customer_id: str, thread_id: str) -> dict:
    return await call_backend("POST", "/sessions", {"customer_id": customer_id, "thread_id": thread_id})


async def send_customer_message(thread_id: str, text: str) -> dict:
    return await call_backend("POST", f"/sessions/{thread_id}/messages", {"text": text})


async def fetch_session_status(thread_id: str) -> dict:
    return await call_backend("GET", f"/sessions/{thread_id}/status")


# ------------------------------------------------------------
# Manager app (every call carries the manager token)
# ------------------------------------------------------------
def manager_headers(manager_token: str) -> dict:
    return {"X-Manager-Token": manager_token}


async def list_pending_escalations(manager_token: str) -> list[dict]:
    return await call_backend("GET", "/escalations?status=pending", headers=manager_headers(manager_token))


async def fetch_escalation(thread_id: str, manager_token: str) -> dict:
    return await call_backend("GET", f"/escalations/{thread_id}", headers=manager_headers(manager_token))


async def resume_escalation(thread_id: str, manager_notes: str, manager_token: str) -> dict:
    return await call_backend(
        "POST", f"/escalations/{thread_id}/resume",
        {"manager_notes": manager_notes}, headers=manager_headers(manager_token),
    )
