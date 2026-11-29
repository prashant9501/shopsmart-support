"""
FastAPI app: the backend's HTTP endpoints.

Run it (from the project root, virtual environment active):
    python -m backend.main            # production-style
    python -m backend.main --reload   # development: restarts on code changes

Endpoints are plain `def` functions on purpose: the LangGraph graph is synchronous,
and FastAPI runs `def` endpoints in a worker thread, so one slow ticket does not
block other requests.
"""

import argparse
import secrets
from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from backend import support_store, ticket_service
from backend.policy_retriever import count_policy_chunks
from backend.schemas import (
    ConversationTurn, CustomerMessageRequest, CustomerMessageResponse, CustomerResponse,
    EscalationDetail, EscalationSummary, HealthResponse, ResumeRequest, ResumeResponse,
    SessionStatusResponse, StartSessionRequest, StartSessionResponse,
)
from backend.settings import get_backend_secrets, get_settings


def build_production_runtime() -> dict:
    """Default runtime: real OpenAI models, ChromaDB and SQLite files from config.yaml."""
    get_backend_secrets()  # stops start-up early if OPENAI_API_KEY or MANAGER_TOKEN is missing
    settings = get_settings()
    runtime = ticket_service.build_runtime(settings)
    if settings.models.check_models_on_start:
        ticket_service.check_model_access(runtime)
    try:
        runtime["policy_chunks"] = count_policy_chunks(settings)
    except Exception:
        runtime["policy_chunks"] = 0
    return runtime


def create_api_app(runtime_builder=build_production_runtime, manager_token: str | None = None) -> FastAPI:
    """Create the FastAPI app. Tests pass their own runtime_builder and manager_token."""

    @asynccontextmanager
    async def lifespan(api_app: FastAPI):
        api_app.state.runtime = runtime_builder()
        api_app.state.manager_token = manager_token or get_backend_secrets()["MANAGER_TOKEN"]
        yield
        ticket_service.close_runtime(api_app.state.runtime)

    api_app = FastAPI(title="ShopSmart Support API", version="1.0.0", lifespan=lifespan)

    # --- Errors -> HTTP status codes ---
    error_status_codes = {
        ticket_service.CustomerNotFoundError: 404,
        ticket_service.SessionNotFoundError: 404,
        ticket_service.NoPendingEscalationError: 404,
        ticket_service.TicketPendingReviewError: 409,
    }
    error_messages = {
        ticket_service.CustomerNotFoundError: "Unknown customer_id",
        ticket_service.SessionNotFoundError: "Unknown chat session",
        ticket_service.NoPendingEscalationError: "No pending review on this thread",
        ticket_service.TicketPendingReviewError: "A manager is reviewing this conversation; please wait for the reply",
    }
    for error_type, status_code in error_status_codes.items():
        def make_handler(code: int, message: str):
            async def handle_known_error(request: Request, error: Exception):
                return JSONResponse(status_code=code, content={"detail": message, "info": str(error)})
            return handle_known_error
        api_app.add_exception_handler(error_type, make_handler(status_code, error_messages[error_type]))

    def get_runtime(request: Request) -> dict:
        return request.app.state.runtime

    def require_manager_token(request: Request, x_manager_token: str | None = Header(default=None)) -> None:
        expected_token = request.app.state.manager_token
        if not x_manager_token or not secrets.compare_digest(x_manager_token, expected_token):
            raise HTTPException(status_code=401, detail="Missing or wrong X-Manager-Token header")

    settings = get_settings()
    api_router = APIRouter(prefix=settings.backend.api_prefix)

    # --- Health ---
    @api_router.get("/health", response_model=HealthResponse)
    def health(runtime: dict = Depends(get_runtime)):
        try:
            support_store.list_pending_escalations(runtime["support_db_path"])
            support_db_ok = True
        except Exception:
            support_db_ok = False
        policy_chunks = runtime.get("policy_chunks", 0)
        model_health = runtime.get("model_health", {})
        all_ok = support_db_ok and policy_chunks > 0 and all(
            health_value in ("ok", "not checked") for health_value in model_health.values()
        )
        return HealthResponse(
            status="ok" if all_ok else "degraded",
            policy_chunks=policy_chunks,
            support_db_ok=support_db_ok,
            model_health=model_health,
        )

    # --- Customer side ---
    @api_router.get("/customers/{customer_id}", response_model=CustomerResponse)
    def get_customer(customer_id: str, runtime: dict = Depends(get_runtime)):
        return ticket_service.get_customer_summary(runtime, customer_id)

    @api_router.post("/sessions", response_model=StartSessionResponse)
    def start_session(body: StartSessionRequest, runtime: dict = Depends(get_runtime)):
        return ticket_service.start_session(runtime, body.customer_id, body.thread_id)

    @api_router.post("/sessions/{thread_id}/messages", response_model=CustomerMessageResponse)
    def send_message(thread_id: str, body: CustomerMessageRequest, runtime: dict = Depends(get_runtime)):
        return ticket_service.handle_customer_message(runtime, thread_id, body.text)

    @api_router.get("/sessions/{thread_id}/status", response_model=SessionStatusResponse)
    def session_status(thread_id: str, runtime: dict = Depends(get_runtime)):
        return ticket_service.get_session_status(runtime, thread_id)

    @api_router.get("/sessions/{thread_id}/messages", response_model=list[ConversationTurn])
    def session_messages(thread_id: str, runtime: dict = Depends(get_runtime)):
        return ticket_service.get_session_messages(runtime, thread_id)

    # --- Manager side (token required) ---
    @api_router.get(
        "/escalations",
        response_model=list[EscalationSummary],
        dependencies=[Depends(require_manager_token)],
    )
    def list_escalations(status: str = "pending", runtime: dict = Depends(get_runtime)):
        if status != "pending":
            raise HTTPException(status_code=400, detail="Only status=pending is supported")
        return ticket_service.list_pending_escalations(runtime)

    @api_router.get(
        "/escalations/{thread_id}",
        response_model=EscalationDetail,
        dependencies=[Depends(require_manager_token)],
    )
    def escalation_detail(thread_id: str, runtime: dict = Depends(get_runtime)):
        return ticket_service.get_escalation_detail(runtime, thread_id)

    @api_router.post(
        "/escalations/{thread_id}/resume",
        response_model=ResumeResponse,
        dependencies=[Depends(require_manager_token)],
    )
    def resume_escalation(thread_id: str, body: ResumeRequest, runtime: dict = Depends(get_runtime)):
        return ticket_service.resume_escalation(runtime, thread_id, body.manager_notes)

    api_app.include_router(api_router)
    return api_app


api_app = create_api_app()


def run_server() -> None:
    argument_parser = argparse.ArgumentParser(description="Run the ShopSmart support backend")
    argument_parser.add_argument("--reload", action="store_true", help="restart on code changes (development)")
    arguments = argument_parser.parse_args()
    settings = get_settings()
    uvicorn.run(
        "backend.main:api_app",
        host=settings.backend.host,
        port=settings.backend.port,
        reload=arguments.reload,
        workers=1,  # one worker: SQLite and the in-process graph are not shared across processes
    )


if __name__ == "__main__":
    run_server()
