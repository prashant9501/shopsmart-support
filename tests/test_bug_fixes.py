"""
One test per notebook bug, plus restart safety. Run before any deployment work:

    pytest -q
"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from backend import ticket_service
from backend.graph import build_classifier_messages, extract_final_answer, recent_customer_turns


# ------------------------------------------------------------
# Bug 1: platinum tickets must reach human review
# ------------------------------------------------------------
def test_classifier_input_contains_customer_tier():
    classifier_messages = build_classifier_messages("Where is my order ORD-00073?", "platinum")
    assert "Customer tier: platinum" in classifier_messages[-1].content


def test_platinum_ticket_pauses_for_manager_and_resumes(build_fake_runtime):
    runtime = build_fake_runtime()
    session = ticket_service.start_session(runtime, "CUST-0010", "thread-mary")   # Mary Thomas, platinum

    first_result = ticket_service.handle_customer_message(
        runtime, session["thread_id"], "Hi, I'm Mary Thomas. Where is my order ORD-00073?"
    )
    assert first_result["status"] == "pending_review"
    assert first_result["route"]["needs_escalation"] is True

    pending_list = ticket_service.list_pending_escalations(runtime)
    assert [item["thread_id"] for item in pending_list] == ["thread-mary"]
    detail = ticket_service.get_escalation_detail(runtime, "thread-mary")
    assert detail["payload"]["customer_tier"] == "platinum"
    assert "Mary" not in detail["payload"]["redacted_text"]          # PII stays redacted

    assert ticket_service.get_session_status(runtime, "thread-mary")["status"] == "pending_review"

    manager_notes = "Offer a 10% discount on the next order and share the tracking details."
    resume_result = ticket_service.resume_escalation(runtime, "thread-mary", manager_notes)
    assert resume_result["status"] == "resolved"
    assert "10% discount" in resume_result["reply"]                  # notes reached the reply

    final_status = ticket_service.get_session_status(runtime, "thread-mary")
    assert final_status["status"] == "answered"
    assert final_status["reply"] == resume_result["reply"]
    assert ticket_service.list_pending_escalations(runtime) == []


def test_new_message_is_refused_while_review_is_pending(build_fake_runtime):
    runtime = build_fake_runtime()
    ticket_service.start_session(runtime, "CUST-0010", "thread-wait")
    ticket_service.handle_customer_message(runtime, "thread-wait", "Where is my order ORD-00073?")
    try:
        ticket_service.handle_customer_message(runtime, "thread-wait", "Hello? Any update?")
        raise AssertionError("expected TicketPendingReviewError")
    except ticket_service.TicketPendingReviewError:
        pass


def test_bronze_order_question_is_answered_without_review(build_fake_runtime):
    runtime = build_fake_runtime()
    ticket_service.start_session(runtime, "CUST-0002", "thread-sarah")   # silver
    result = ticket_service.handle_customer_message(
        runtime, "thread-sarah", "What's the tracking number for order ORD-00050?"
    )
    assert result["status"] == "answered"
    assert "quick_answer_lookup" in result["route"]["path"]


# ------------------------------------------------------------
# Bug 2: the specialist reply must be the agent's final answer
# ------------------------------------------------------------
def test_extract_final_answer_skips_tool_output():
    agent_messages = [
        HumanMessage(content="context"),
        AIMessage(content="", tool_calls=[{"name": "lookup_order", "args": {}, "id": "call_1"}]),
        ToolMessage(content="raw tool json", tool_call_id="call_1"),
        AIMessage(content="Order ORD-00032 is eligible for a full refund of $54.99."),
    ]
    assert extract_final_answer(agent_messages) == "Order ORD-00032 is eligible for a full refund of $54.99."


def test_extract_final_answer_handles_content_blocks():
    agent_messages = [AIMessage(content=[{"type": "text", "text": "Block answer"}])]
    assert extract_final_answer(agent_messages) == "Block answer"


def test_returns_reply_uses_specialist_answer_not_tool_output(build_fake_runtime):
    runtime = build_fake_runtime()
    ticket_service.start_session(runtime, "CUST-0007", "thread-david")
    result = ticket_service.handle_customer_message(
        runtime, "thread-david", "The product I received is damaged. Order ORD-00032."
    )
    assert result["status"] == "answered"
    assert "eligible for a full refund" in result["reply"]
    assert "must NOT reach the customer" not in result["reply"]


# ------------------------------------------------------------
# Bug 3: follow-up messages keep the earlier context
# ------------------------------------------------------------
def test_recent_customer_turns_excludes_current_message():
    thread_messages = [
        HumanMessage(content="turn one ORD-00002"),
        AIMessage(content="classified"),
        HumanMessage(content="turn two"),
        HumanMessage(content="current turn"),
    ]
    assert recent_customer_turns(thread_messages, 6) == ["turn one ORD-00002", "turn two"]
    assert recent_customer_turns(thread_messages, 1) == ["turn two"]


def test_follow_up_specialist_sees_earlier_order_id(build_fake_runtime, recorded_specialist_inputs):
    runtime = build_fake_runtime()
    ticket_service.start_session(runtime, "CUST-0001", "thread-john")
    ticket_service.handle_customer_message(
        runtime, "thread-john", "Hi, I ordered a Bluetooth Speaker last week. Order ORD-00002. Has it been delivered?"
    )
    ticket_service.handle_customer_message(
        runtime, "thread-john", "Thanks for checking. Actually, I want to return it. The speaker has a buzzing sound."
    )
    returns_inputs = [item for item in recorded_specialist_inputs if item["specialist"] == "returns_specialist"]
    assert returns_inputs, "the follow-up should reach the returns specialist"
    assert "ORD-00002" in returns_inputs[-1]["context"]
    assert "John" not in returns_inputs[-1]["context"]               # still PII-free


# ------------------------------------------------------------
# Restart safety: a paused ticket survives a backend restart
# ------------------------------------------------------------
def test_paused_ticket_survives_restart(build_fake_runtime):
    first_runtime = build_fake_runtime()
    ticket_service.start_session(first_runtime, "CUST-0010", "thread-restart")
    ticket_service.handle_customer_message(first_runtime, "thread-restart", "Where is my order ORD-00073?")
    ticket_service.close_runtime(first_runtime)

    second_runtime = build_fake_runtime()   # same database files, fresh process state
    assert ticket_service.get_session_status(second_runtime, "thread-restart")["status"] == "pending_review"
    resume_result = ticket_service.resume_escalation(second_runtime, "thread-restart", "Apologise and expedite shipping.")
    assert "expedite shipping" in resume_result["reply"]
