"""
Shared test fixtures.

The tests never call OpenAI. They build the real graph, the real SQLite
checkpointer and the real support store, but with fake models:
  - fake classifier : decides category/priority from keywords in the text
  - fake specialists: return a realistic agent message list (tool call, tool
                      output, final answer) and record what they were sent
  - fake formatter  : returns the specialist response with a prefix
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda

from backend.graph import TicketClassification, message_text
from backend.settings import load_project_settings
from backend import ticket_service


@pytest.fixture
def settings():
    return load_project_settings()


def fake_classify(messages):
    """Keyword-based stand-in for the LLM classifier."""
    ticket_text = message_text(messages[-1]).lower()
    if "return" in ticket_text or "damaged" in ticket_text or "buzzing" in ticket_text:
        category = "returns"
    elif "charge" in ticket_text or "billing" in ticket_text:
        category = "billing"
    elif "warranty" in ticket_text:
        category = "product_inquiry"
    else:
        category = "order_status"
    # The bug-1 fix sends the tier; a platinum order question is rated high.
    priority = "high" if "customer tier: platinum" in ticket_text else "low"
    return TicketClassification(
        category=category, priority=priority, confidence=0.95,
        requires_escalation=False, reasoning="fake classifier",
    )


def make_fake_specialist(specialist_name: str, recorded_inputs: list):
    """Returns an agent-shaped runnable with the message pattern a real agent produces."""
    def run_fake_agent(agent_input):
        context_text = message_text(agent_input["messages"][-1])
        recorded_inputs.append({"specialist": specialist_name, "context": context_text})
        tool_call_id = f"call_{specialist_name}"
        return {
            "messages": [
                HumanMessage(content=context_text),
                AIMessage(content="", tool_calls=[{"name": "lookup_order", "args": {"order_id": "ORD-00032"}, "id": tool_call_id}]),
                ToolMessage(content='{"raw": "tool output that must NOT reach the customer"}', tool_call_id=tool_call_id),
                AIMessage(content=f"{specialist_name} final answer: order ORD-00032 is eligible for a full refund."),
            ]
        }
    return RunnableLambda(run_fake_agent)


def fake_format(messages):
    prompt_text = message_text(messages[-1])
    specialist_response = prompt_text.split("Original response to reformat:\n")[-1]
    return AIMessage(content=f"FORMATTED: {specialist_response}")


@pytest.fixture
def recorded_specialist_inputs():
    return []


@pytest.fixture
def build_fake_runtime(settings, tmp_path, recorded_specialist_inputs):
    """Factory: build a runtime on database files inside tmp_path (call again to simulate a restart)."""
    def builder():
        specialist_agents = {
            specialist_name: make_fake_specialist(specialist_name, recorded_specialist_inputs)
            for specialist_name in ["order_specialist", "returns_specialist", "billing_specialist", "product_specialist"]
        }
        return ticket_service.build_runtime(
            settings,
            ticket_classifier=RunnableLambda(fake_classify),
            specialist_agents=specialist_agents,
            formatter_model=RunnableLambda(fake_format),
            checkpoints_db_path=tmp_path / "checkpoints.db",
            support_db_path=tmp_path / "support.db",
        )
    return builder
