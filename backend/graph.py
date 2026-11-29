"""
The LangGraph support workflow (notebook Sections 7, 8, 10, 11, 13-16).

Flow:  START -> supervisor -> (quick_answer | 4 specialists | escalation) -> format_response -> END

The three notebook bugs are fixed here:
  Bug 1  The supervisor never saw the customer's tier, so a platinum ticket could be
         rated "low" and skip human review. Fix: the tier is now part of the classifier
         input and prompt; escalation rules come from config.yaml.
  Bug 2  The specialist reply was read from the wrong message (a tool output).
         Fix: extract_final_answer() takes the last AI message that has no tool calls.
  Bug 3  Specialists saw only the current message, so follow-ups lost context.
         Fix: recent customer turns from the thread are passed to the specialist.

All models are passed in (build_support_graph), so tests can run with fakes.
"""

import re
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from backend.pii_redaction import restore_pii
from backend.settings import ProjectSettings

SPECIALIST_FALLBACK_REPLY = (
    "I apologize, but I was unable to process your request. Let me transfer you to a human agent."
)


# ------------------------------------------------------------
# State (Section 7)
# ------------------------------------------------------------
class CustomerSupportState(TypedDict):
    """Shared state that flows through every node of the graph."""
    messages: Annotated[list, add_messages]   # whole thread: grows turn by turn
    ticket_id: str
    customer_id: str
    customer_tier: str                        # bronze / silver / platinum
    ticket_text: str                          # original text (with PII) - NEVER sent to an LLM
    redacted_text: str                        # PII-redacted text - the only text an LLM sees
    category: str
    priority: str
    classification_confidence: float
    specialist_response: str
    needs_escalation: bool
    human_notes: str
    final_response: str
    tools_used: list[str]
    pii_mapping: dict


# ------------------------------------------------------------
# Classification model (Section 8)
# ------------------------------------------------------------
class TicketClassification(BaseModel):
    """Structured output the supervisor LLM must return."""
    category: Literal[
        "order_status", "returns", "billing", "product_inquiry", "technical", "escalation"
    ] = Field(description="The primary category of the support ticket")
    priority: Literal["low", "medium", "high", "critical"] = Field(
        description="Priority level based on urgency AND the customer tier given in the input"
    )
    confidence: float = Field(
        description="Confidence score between 0.0 and 1.0 for the classification", ge=0.0, le=1.0
    )
    requires_escalation: bool = Field(
        description=(
            "True if the ticket should be escalated to a human manager. "
            "Escalate when: (1) customer explicitly requests a manager, "
            "(2) ticket mentions legal action or social media threats, "
            "(3) category is 'escalation', or "
            "(4) issue involves a high-value dispute over $500."
        )
    )
    reasoning: str = Field(description="Brief explanation of why this category and priority were chosen")


SUPERVISOR_SYSTEM_PROMPT = """You are the ticket classification supervisor for ShopSmart customer support.

Your job is to classify incoming support tickets into the correct category and priority.
Each ticket comes with the customer's loyalty tier (bronze, silver or platinum).

Categories:
- order_status: Questions about where an order is, tracking info, delivery estimates
- returns: Return requests, exchange requests, damaged/defective items
- billing: Payment issues, charges, invoices, refund status
- product_inquiry: Product questions, availability, specifications, recommendations
- technical: Account access issues, website problems, password resets
- escalation: Customer explicitly requests a manager, mentions legal action, or expresses extreme dissatisfaction

Priority guidelines:
- low: Simple questions, informational requests
- medium: Standard issues requiring action
- high: Urgent issues, frustrated customers, time-sensitive problems
- critical: Legal threats, safety issues, high-value disputes ($500+)

Customer tier rule:
- Platinum customers are VIP. Any platinum ticket about an order, delivery, return, refund
  or charge that is not yet resolved is at least "high" priority.
- Bronze and silver tickets follow the guidelines above unchanged.

Escalation triggers (set requires_escalation=True):
- Customer explicitly asks for a manager or supervisor
- Mentions legal action, lawyer, or regulatory complaint
- Mentions social media threats ("I'll post this everywhere")
- Category is clearly 'escalation'
- High-value dispute over $500

Be precise and confident in your classification."""


def build_ticket_classifier(chat_model):
    """The supervisor's structured-output classifier."""
    return chat_model.with_structured_output(TicketClassification)


def build_classifier_messages(redacted_text: str, customer_tier: str) -> list[BaseMessage]:
    """Bug 1 fix: the customer tier is now part of what the classifier sees."""
    return [
        SystemMessage(content=SUPERVISOR_SYSTEM_PROMPT),
        HumanMessage(
            content=f"Customer tier: {customer_tier}\n\nClassify this support ticket:\n\n{redacted_text}"
        ),
    ]


# ------------------------------------------------------------
# Helpers for the bug fixes
# ------------------------------------------------------------
def message_text(message: BaseMessage) -> str:
    """Plain text of a message, whether its content is a string or a list of blocks."""
    content = message.content
    if isinstance(content, str):
        return content
    text_parts = []
    for block in content:
        if isinstance(block, str):
            text_parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            text_parts.append(block.get("text", ""))
    return "".join(text_parts)


def extract_final_answer(agent_messages: list[BaseMessage]) -> str:
    """Bug 2 fix: return the agent's final answer.

    The notebook skipped every message that HAS a `tool_calls` attribute. Every
    AIMessage has one (often an empty list), so it returned a ToolMessage instead.
    Here we take the last AIMessage whose tool_calls list is empty.
    """
    for message in reversed(agent_messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            answer_text = message_text(message).strip()
            if answer_text:
                return answer_text
    return ""


def recent_customer_turns(thread_messages: list[BaseMessage], history_turns: int) -> list[str]:
    """Bug 3 fix: the customer's earlier messages in this thread (oldest first).

    The last HumanMessage is the current turn, so it is left out.
    All texts here are already PII-redacted.
    """
    customer_texts = [message_text(message) for message in thread_messages if isinstance(message, HumanMessage)]
    earlier_texts = customer_texts[:-1]
    if history_turns <= 0:
        return []
    return earlier_texts[-history_turns:]


def build_specialist_context(state: CustomerSupportState, history_turns: int) -> str:
    """The message a specialist receives: ticket facts, recent turns, current message."""
    earlier_turns = recent_customer_turns(state.get("messages", []), history_turns)
    context_lines = [
        f"Customer ID: {state.get('customer_id', 'unknown')}",
        f"Customer tier: {state.get('customer_tier', 'unknown')}",
        f"Ticket Category: {state.get('category', 'unknown')}",
        f"Priority: {state.get('priority', 'unknown')}",
    ]
    if earlier_turns:
        context_lines.append("")
        context_lines.append("Earlier messages from this customer in this conversation (oldest first):")
        context_lines.extend(f"- {turn_text}" for turn_text in earlier_turns)
    context_lines.append("")
    context_lines.append("Current customer message:")
    context_lines.append(state["redacted_text"])
    return "\n".join(context_lines)


def decide_escalation(
    classification: TicketClassification, customer_tier: str, settings: ProjectSettings
) -> bool:
    """Business rules on top of the LLM's own escalation flag."""
    escalation_rules = settings.escalation
    if classification.requires_escalation:
        return True
    if customer_tier == "platinum" and classification.priority in escalation_rules.platinum_priorities:
        return True
    if classification.confidence < escalation_rules.confidence_threshold:
        return True
    if classification.category == "escalation":
        return True
    return False


def build_escalation_reason(state: CustomerSupportState, settings: ProjectSettings) -> str:
    reasons = []
    if state.get("customer_tier") == "platinum":
        reasons.append("Platinum customer (VIP)")
    if state.get("category") == "escalation":
        reasons.append("Customer requested escalation")
    confidence = state.get("classification_confidence", 0.0)
    if confidence < settings.escalation.confidence_threshold:
        reasons.append(f"Low classification confidence ({confidence:.2f})")
    if state.get("priority") in ["high", "critical"]:
        reasons.append(f"{state['priority'].capitalize()} priority ticket")
    return "; ".join(reasons) if reasons else "Manual escalation"


# ------------------------------------------------------------
# Graph builder
# ------------------------------------------------------------
def build_support_graph(
    ticket_classifier,
    specialist_agents: dict,
    formatter_model,
    data_store: dict,
    settings: ProjectSettings,
    checkpointer,
):
    """Assemble and compile the support graph.

    ticket_classifier   runnable: list of messages -> TicketClassification
    specialist_agents   dict: specialist name -> runnable agent ({"messages": [...]} in and out)
    formatter_model     chat model used to write the customer-facing reply
    checkpointer        LangGraph checkpointer (SQLite in production)
    """
    customers_by_id = data_store["customers"]
    orders_by_id = data_store["orders"]
    order_id_pattern = settings.routing.order_id_pattern
    history_turns = settings.conversation.history_turns

    # --- Supervisor (Section 10) ---
    def supervisor_router(state: CustomerSupportState) -> dict:
        customer_tier = state.get("customer_tier", "bronze")
        classification = ticket_classifier.invoke(
            build_classifier_messages(state["redacted_text"], customer_tier)
        )
        needs_escalation = decide_escalation(classification, customer_tier, settings)
        return {
            "category": classification.category,
            "priority": classification.priority,
            "classification_confidence": classification.confidence,
            "needs_escalation": needs_escalation,
            "tools_used": ["supervisor_classifier"],
            "messages": [
                AIMessage(
                    content=f"Ticket classified as {classification.category} "
                            f"(priority: {classification.priority})"
                )
            ],
        }

    # --- Quick answer, no LLM (Section 11) ---
    def quick_answer_node(state: CustomerSupportState) -> dict:
        tools_used = state.get("tools_used", [])
        order_match = re.search(order_id_pattern, state["redacted_text"])
        if not order_match:
            return {
                "specialist_response": "I'd be happy to help with your order. Could you please provide your order number?",
                "tools_used": tools_used + ["quick_answer_fallback"],
            }

        order_id = order_match.group()
        if order_id not in orders_by_id:
            return {
                "specialist_response": f"I could not find order {order_id} in our system. "
                                       "Please double-check the order number and try again.",
                "tools_used": tools_used + ["quick_answer_lookup"],
            }

        order = orders_by_id[order_id]
        order_status = order["status"]
        tracking_number = order["tracking_number"]
        estimated_delivery = order["estimated_delivery"][:10]
        items_summary = ", ".join(item["name"] for item in order["items"])
        status_messages = {
            "delivered": f"Your order {order_id} ({items_summary}) has been delivered. Tracking: {tracking_number}.",
            "in_transit": f"Your order {order_id} ({items_summary}) is currently in transit. "
                          f"Tracking: {tracking_number}. Estimated delivery: {estimated_delivery}.",
            "processing": f"Your order {order_id} ({items_summary}) is currently being processed. "
                          f"Tracking will be available once shipped. Estimated delivery: {estimated_delivery}.",
            "cancelled": f"Your order {order_id} ({items_summary}) was cancelled. "
                         "If you did not request this cancellation, please let us know.",
        }
        return {
            "specialist_response": status_messages.get(order_status, f"Your order {order_id} has status: {order_status}."),
            "tools_used": tools_used + ["quick_answer_lookup"],
        }

    # --- Specialists (Section 13, with bug fixes 2 and 3) ---
    def invoke_specialist(specialist_name: str, state: CustomerSupportState) -> dict:
        specialist_agent = specialist_agents[specialist_name]
        agent_result = specialist_agent.invoke(
            {"messages": [HumanMessage(content=build_specialist_context(state, history_turns))]}
        )
        response_text = extract_final_answer(agent_result.get("messages", [])) or SPECIALIST_FALLBACK_REPLY
        return {
            "specialist_response": response_text,
            "tools_used": state.get("tools_used", []) + [specialist_name],
            "messages": [AIMessage(content=f"[{specialist_name}] {response_text[:200]}")],
        }

    def handle_order(state: CustomerSupportState) -> dict:
        return invoke_specialist("order_specialist", state)

    def handle_returns(state: CustomerSupportState) -> dict:
        return invoke_specialist("returns_specialist", state)

    def handle_billing(state: CustomerSupportState) -> dict:
        return invoke_specialist("billing_specialist", state)

    def handle_product(state: CustomerSupportState) -> dict:
        return invoke_specialist("product_specialist", state)

    # --- Human-in-the-loop escalation (Section 14) ---
    def escalation_hitl_node(state: CustomerSupportState) -> dict:
        escalation_reason = build_escalation_reason(state, settings)
        human_input = interrupt({
            "action": "escalation_review",
            "ticket_id": state.get("ticket_id", "unknown"),
            "customer_id": state.get("customer_id", "unknown"),
            "customer_tier": state.get("customer_tier", "unknown"),
            "category": state.get("category", "unknown"),
            "priority": state.get("priority", "unknown"),
            "classification_confidence": state.get("classification_confidence", 0.0),
            "redacted_text": state["redacted_text"],
            "earlier_messages": recent_customer_turns(state.get("messages", []), history_turns),
            "escalation_reason": escalation_reason,
            "instructions": (
                "Please review this ticket and provide:\n"
                "1. Your resolution notes\n"
                "2. Any special instructions for the customer response"
            ),
        })
        human_notes = human_input if isinstance(human_input, str) else str(human_input)
        return {
            "specialist_response": f"[Manager Review] {human_notes}",
            "human_notes": human_notes,
            "tools_used": state.get("tools_used", []) + ["escalation_hitl"],
            "messages": [AIMessage(content=f"Ticket escalated. Manager notes: {human_notes[:200]}")],
        }

    # --- Response formatter (Section 15) ---
    def format_response_node(state: CustomerSupportState) -> dict:
        customer_id = state.get("customer_id", "")
        customer_first_name = "Valued Customer"
        if customer_id in customers_by_id:
            customer_first_name = customers_by_id[customer_id]["name"].split()[0]

        format_prompt = f"""Rewrite the following customer support response as a professional,
friendly chat reply from ShopSmart Customer Support.

Customer's first name: {customer_first_name}
Ticket ID: {state.get('ticket_id', '')}

Guidelines:
- Start with a personalized greeting using the customer's first name
- Be empathetic and professional
- Include all the specific details from the response (order numbers, tracking, dates, amounts)
- If the response contains manager notes, turn them into a reply to the customer; never mention internal notes
- End with an offer for further assistance
- Sign off as "ShopSmart Customer Support Team"
- Keep it concise but complete

Original response to reformat:
{state.get('specialist_response', '')}"""

        formatted_message = formatter_model.invoke([HumanMessage(content=format_prompt)])
        final_response = restore_pii(message_text(formatted_message), state.get("pii_mapping", {}))
        return {
            "final_response": final_response,
            "tools_used": state.get("tools_used", []) + ["response_formatter"],
        }

    # --- Routing (Section 16) ---
    def route_ticket(state: CustomerSupportState) -> str:
        if state.get("needs_escalation", False):
            return "escalation"
        category = state.get("category", "")
        if category == "order_status":
            if re.search(order_id_pattern, state.get("redacted_text", "")):
                return "quick_answer"
            return "order_handler"
        category_to_handler = {
            "returns": "returns_handler",
            "billing": "billing_handler",
            "product_inquiry": "product_handler",
            "technical": "order_handler",   # technical issues go to the order specialist for now
            "escalation": "escalation",
        }
        return category_to_handler.get(category, "order_handler")

    graph_builder = StateGraph(CustomerSupportState)
    graph_builder.add_node("supervisor", supervisor_router)
    graph_builder.add_node("quick_answer", quick_answer_node)
    graph_builder.add_node("order_handler", handle_order)
    graph_builder.add_node("returns_handler", handle_returns)
    graph_builder.add_node("billing_handler", handle_billing)
    graph_builder.add_node("product_handler", handle_product)
    graph_builder.add_node("escalation", escalation_hitl_node)
    graph_builder.add_node("format_response", format_response_node)

    graph_builder.add_edge(START, "supervisor")
    handler_names = [
        "quick_answer", "order_handler", "returns_handler",
        "billing_handler", "product_handler", "escalation",
    ]
    graph_builder.add_conditional_edges(
        "supervisor", route_ticket, {handler_name: handler_name for handler_name in handler_names}
    )
    for handler_name in handler_names:
        graph_builder.add_edge(handler_name, "format_response")
    graph_builder.add_edge("format_response", END)

    return graph_builder.compile(checkpointer=checkpointer)
