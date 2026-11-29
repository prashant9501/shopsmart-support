"""
Ticket service: everything the API endpoints do, as plain functions (notebook Section 18).

The "runtime" is a dictionary built once at start-up by build_runtime(). It holds
the settings, the data, the compiled graph and the database paths. Tests build it
with fake models; production builds it with OpenAI models.
"""

import sqlite3
import uuid

from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from backend import support_store
from backend.agents import build_specialist_agents
from backend.data_store import load_data_store
from backend.graph import build_support_graph, build_ticket_classifier
from backend.pii_redaction import redact_pii
from backend.policy_retriever import build_policy_retriever
from backend.settings import ProjectSettings, resolve_project_path
from backend.tools import build_support_tools


# ------------------------------------------------------------
# Errors the API turns into HTTP status codes
# ------------------------------------------------------------
class CustomerNotFoundError(LookupError):
    """404: the customer_id is not in customers.json."""


class SessionNotFoundError(LookupError):
    """404: no chat session with this thread_id."""


class TicketPendingReviewError(RuntimeError):
    """409: this thread is waiting for a manager; no new message until then."""


class NoPendingEscalationError(LookupError):
    """404: nothing to resume on this thread."""


# ------------------------------------------------------------
# Runtime
# ------------------------------------------------------------
def build_runtime(
    settings: ProjectSettings,
    ticket_classifier=None,
    specialist_agents: dict | None = None,
    formatter_model=None,
    policy_retriever=None,
    checkpoints_db_path=None,
    support_db_path=None,
) -> dict:
    """Build everything the service needs. Any argument left as None gets the production default."""
    data_store = load_data_store(settings)

    primary_model = None
    if ticket_classifier is None or specialist_agents is None:
        primary_model = ChatOpenAI(model=settings.models.primary)
    if formatter_model is None:
        formatter_model = ChatOpenAI(model=settings.models.secondary)
    if ticket_classifier is None:
        ticket_classifier = build_ticket_classifier(primary_model)
    if specialist_agents is None:
        if policy_retriever is None:
            policy_retriever = build_policy_retriever(settings)
        support_tools = build_support_tools(data_store, policy_retriever)
        specialist_agents = build_specialist_agents(primary_model, support_tools)

    checkpoints_path = checkpoints_db_path or resolve_project_path(settings.paths.checkpoints_db)
    support_path = support_db_path or resolve_project_path(settings.paths.support_db)
    checkpoints_path.parent.mkdir(parents=True, exist_ok=True)

    # One shared connection; SqliteSaver serialises access with its own lock.
    checkpoint_connection = sqlite3.connect(checkpoints_path, check_same_thread=False)
    checkpointer = SqliteSaver(checkpoint_connection)

    support_store.initialize_support_db(support_path)

    support_graph = build_support_graph(
        ticket_classifier=ticket_classifier,
        specialist_agents=specialist_agents,
        formatter_model=formatter_model,
        data_store=data_store,
        settings=settings,
        checkpointer=checkpointer,
    )
    return {
        "settings": settings,
        "data_store": data_store,
        "graph": support_graph,
        "checkpoint_connection": checkpoint_connection,
        "support_db_path": support_path,
        "primary_model": primary_model,
        "formatter_model": formatter_model,
        "model_health": {},
    }


def close_runtime(runtime: dict) -> None:
    runtime["checkpoint_connection"].close()


def check_model_access(runtime: dict) -> dict:
    """One tiny call per model, so a missing model or a bad key shows up at start-up."""
    model_health = {}
    models_to_check = {
        runtime["settings"].models.primary: runtime.get("primary_model"),
        runtime["settings"].models.secondary: runtime.get("formatter_model"),
    }
    for model_name, chat_model in models_to_check.items():
        if chat_model is None:
            model_health[model_name] = "not checked"
            continue
        try:
            chat_model.invoke([HumanMessage(content="Reply with the single word OK.")])
            model_health[model_name] = "ok"
        except Exception as error:  # report, do not crash the server
            model_health[model_name] = f"error: {type(error).__name__}: {str(error)[:200]}"
    runtime["model_health"] = model_health
    return model_health


def graph_config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def customer_first_name(runtime: dict, customer_id: str) -> str:
    customer = runtime["data_store"]["customers"].get(customer_id)
    return customer["name"].split()[0] if customer else "there"


# ------------------------------------------------------------
# Customers and sessions
# ------------------------------------------------------------
def get_customer_summary(runtime: dict, customer_id: str) -> dict:
    customer = runtime["data_store"]["customers"].get(customer_id)
    if customer is None:
        raise CustomerNotFoundError(customer_id)
    return {
        "customer_id": customer_id,
        "first_name": customer["name"].split()[0],
        "tier": customer["tier"],
    }


def start_session(runtime: dict, customer_id: str, thread_id: str | None) -> dict:
    """Create the session, or return it unchanged if it already exists (a resumed chat)."""
    customer_summary = get_customer_summary(runtime, customer_id)
    session_thread_id = thread_id or str(uuid.uuid4())
    existing_session = support_store.get_session(runtime["support_db_path"], session_thread_id)
    if existing_session and existing_session["customer_id"] != customer_id:
        raise SessionNotFoundError(f"Thread {session_thread_id} belongs to another customer")
    support_store.create_session(runtime["support_db_path"], session_thread_id, customer_id)
    return {"thread_id": session_thread_id, **customer_summary}


def require_session(runtime: dict, thread_id: str) -> dict:
    chat_session = support_store.get_session(runtime["support_db_path"], thread_id)
    if chat_session is None:
        raise SessionNotFoundError(thread_id)
    return chat_session


# ------------------------------------------------------------
# One customer message -> one graph run
# ------------------------------------------------------------
def build_initial_state(runtime: dict, ticket_id: str, customer_id: str, text: str) -> dict:
    customers_by_id = runtime["data_store"]["customers"]
    customer_tier = customers_by_id.get(customer_id, {}).get("tier", "bronze")
    redacted_text, pii_mapping = redact_pii(text, customers_by_id, customer_id)
    return {
        "messages": [HumanMessage(content=redacted_text)],
        "ticket_id": ticket_id,
        "customer_id": customer_id,
        "customer_tier": customer_tier,
        "ticket_text": text,
        "redacted_text": redacted_text,
        "category": "",
        "priority": "",
        "classification_confidence": 0.0,
        "specialist_response": "",
        "needs_escalation": False,
        "human_notes": "",
        "final_response": "",
        "tools_used": [],
        "pii_mapping": pii_mapping,
    }


def route_summary(graph_values: dict) -> dict:
    return {
        "category": graph_values.get("category", ""),
        "priority": graph_values.get("priority", ""),
        "confidence": graph_values.get("classification_confidence", 0.0),
        "needs_escalation": graph_values.get("needs_escalation", False),
        "path": list(graph_values.get("tools_used", [])),
    }


def pending_review_reply(runtime: dict, customer_id: str, ticket_id: str) -> str:
    return (
        f"Thank you, {customer_first_name(runtime, customer_id)}. Your request ({ticket_id}) needs a quick "
        "review by a ShopSmart support manager. Please keep this chat open: the reply will appear here "
        "as soon as it is ready."
    )


def handle_customer_message(runtime: dict, thread_id: str, text: str) -> dict:
    """Run the graph for one customer message.

    Returns status 'answered' with the reply, or 'pending_review' when the graph
    paused at the HITL escalation node (detected from the saved checkpoint).
    """
    chat_session = require_session(runtime, thread_id)
    support_db_path = runtime["support_db_path"]
    if support_store.get_pending_escalation(support_db_path, thread_id):
        raise TicketPendingReviewError(thread_id)

    customer_id = chat_session["customer_id"]
    ticket_id = f"WEB-{uuid.uuid4().hex[:8].upper()}"
    support_graph = runtime["graph"]
    config = graph_config(thread_id)

    support_store.add_turn(support_db_path, thread_id, "customer", text, ticket_id)
    graph_result = support_graph.invoke(build_initial_state(runtime, ticket_id, customer_id, text), config)

    snapshot = support_graph.get_state(config)
    if snapshot.interrupts:
        interrupt_payload = snapshot.interrupts[0].value
        support_store.add_escalation(
            support_db_path,
            ticket_id=ticket_id,
            thread_id=thread_id,
            customer_id=customer_id,
            customer_tier=interrupt_payload.get("customer_tier", ""),
            reason=interrupt_payload.get("escalation_reason", ""),
            interrupt_payload=interrupt_payload,
        )
        holding_reply = pending_review_reply(runtime, customer_id, ticket_id)
        support_store.add_turn(support_db_path, thread_id, "assistant", holding_reply, ticket_id)
        return {
            "status": "pending_review",
            "ticket_id": ticket_id,
            "reply": holding_reply,
            "route": route_summary(snapshot.values),
        }

    final_reply = graph_result.get("final_response", "") or "Sorry, no response was generated."
    support_store.add_turn(support_db_path, thread_id, "assistant", final_reply, ticket_id)
    return {
        "status": "answered",
        "ticket_id": ticket_id,
        "reply": final_reply,
        "route": route_summary(graph_result),
    }


def get_session_status(runtime: dict, thread_id: str) -> dict:
    """What the customer app polls every few seconds while a review is pending."""
    require_session(runtime, thread_id)
    latest_escalation = support_store.get_latest_escalation(runtime["support_db_path"], thread_id)
    if latest_escalation is None:
        return {"status": "idle", "ticket_id": None, "reply": None}
    if latest_escalation["status"] == "pending":
        return {"status": "pending_review", "ticket_id": latest_escalation["ticket_id"], "reply": None}
    return {
        "status": "answered",
        "ticket_id": latest_escalation["ticket_id"],
        "reply": latest_escalation["final_reply"],
    }


def get_session_messages(runtime: dict, thread_id: str) -> list[dict]:
    require_session(runtime, thread_id)
    return support_store.list_turns(runtime["support_db_path"], thread_id)


# ------------------------------------------------------------
# Manager side
# ------------------------------------------------------------
def escalation_summary(escalation: dict) -> dict:
    return {
        "thread_id": escalation["thread_id"],
        "ticket_id": escalation["ticket_id"],
        "customer_id": escalation["customer_id"],
        "customer_tier": escalation["customer_tier"],
        "reason": escalation["reason"],
        "created_at": escalation["created_at"],
    }


def list_pending_escalations(runtime: dict) -> list[dict]:
    pending_escalations = support_store.list_pending_escalations(runtime["support_db_path"])
    return [escalation_summary(escalation) for escalation in pending_escalations]


def get_escalation_detail(runtime: dict, thread_id: str) -> dict:
    pending_escalation = support_store.get_pending_escalation(runtime["support_db_path"], thread_id)
    if pending_escalation is None:
        raise NoPendingEscalationError(thread_id)
    return {**escalation_summary(pending_escalation), "payload": pending_escalation["payload"]}


def resume_escalation(runtime: dict, thread_id: str, manager_notes: str) -> dict:
    """Resume the paused graph with the manager's notes; the formatter writes the reply."""
    support_db_path = runtime["support_db_path"]
    pending_escalation = support_store.get_pending_escalation(support_db_path, thread_id)
    if pending_escalation is None:
        raise NoPendingEscalationError(thread_id)

    support_graph = runtime["graph"]
    config = graph_config(thread_id)
    if not support_graph.get_state(config).interrupts:
        # The checkpoint is no longer paused (should not happen); close the row honestly.
        support_store.mark_escalation_resolved(
            support_db_path, pending_escalation["ticket_id"], manager_notes,
            "Your request has been reviewed. Please send us a new message if you need anything else.",
        )
        raise NoPendingEscalationError(f"Thread {thread_id} is not paused")

    graph_result = support_graph.invoke(Command(resume=manager_notes), config)
    final_reply = graph_result.get("final_response", "") or "Your request has been reviewed by our team."
    support_store.mark_escalation_resolved(support_db_path, pending_escalation["ticket_id"], manager_notes, final_reply)
    support_store.add_turn(support_db_path, thread_id, "assistant", final_reply, pending_escalation["ticket_id"])
    return {"status": "resolved", "ticket_id": pending_escalation["ticket_id"], "reply": final_reply}
