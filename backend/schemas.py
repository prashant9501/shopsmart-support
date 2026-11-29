"""Request and response models for the FastAPI endpoints."""

from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str
    policy_chunks: int
    support_db_ok: bool
    model_health: dict[str, str]


class CustomerResponse(BaseModel):
    customer_id: str
    first_name: str
    tier: str


class StartSessionRequest(BaseModel):
    customer_id: str = Field(examples=["CUST-0001"])
    thread_id: str | None = Field(
        default=None, description="The Chainlit thread id; reused when a chat is resumed"
    )


class StartSessionResponse(BaseModel):
    thread_id: str
    customer_id: str
    first_name: str
    tier: str


class CustomerMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000, examples=["Where is my order ORD-00050?"])


class RouteSummary(BaseModel):
    category: str
    priority: str
    confidence: float
    needs_escalation: bool
    path: list[str]


class CustomerMessageResponse(BaseModel):
    status: Literal["answered", "pending_review"]
    ticket_id: str
    reply: str
    route: RouteSummary


class SessionStatusResponse(BaseModel):
    status: Literal["idle", "pending_review", "answered"]
    ticket_id: str | None
    reply: str | None


class ConversationTurn(BaseModel):
    role: Literal["customer", "assistant"]
    text: str
    ticket_id: str | None
    created_at: str


class EscalationSummary(BaseModel):
    thread_id: str
    ticket_id: str
    customer_id: str
    customer_tier: str
    reason: str
    created_at: str


class EscalationDetail(EscalationSummary):
    payload: dict


class ResumeRequest(BaseModel):
    manager_notes: str = Field(min_length=1, max_length=4000)


class ResumeResponse(BaseModel):
    status: Literal["resolved"]
    ticket_id: str
    reply: str
