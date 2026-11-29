"""
Manager console (Chainlit), port 8002 locally, 8080 on EC2.

Run from the project root:
    chainlit run frontend/manager_app.py --host 127.0.0.1 --port 8002 -w     (development)

Login: username "manager", password MANAGER_PASSWORD from .env.
The manager reviews paused tickets and adds notes; the formatter turns the notes
into the customer's reply (the manager does not edit the reply directly).
"""

import json
import secrets

import chainlit as cl

import api_client
from frontend_config import load_frontend_secrets

MANAGER_SECRETS = load_frontend_secrets(["MANAGER_PASSWORD", "MANAGER_TOKEN", "CHAINLIT_AUTH_SECRET"])
MANAGER_USERNAME = "manager"
NOTES_TIMEOUT_SECONDS = 1800   # 30 minutes to write the notes


@cl.password_auth_callback
async def authenticate_manager(username: str, password: str):
    username_ok = secrets.compare_digest(username.strip().lower(), MANAGER_USERNAME)
    password_ok = secrets.compare_digest(password, MANAGER_SECRETS["MANAGER_PASSWORD"])
    if username_ok and password_ok:
        return cl.User(identifier=MANAGER_USERNAME, metadata={"role": "manager"})
    return None


def refresh_action() -> cl.Action:
    return cl.Action(name="refresh_queue", payload={}, label="Refresh queue")


async def show_pending_queue() -> None:
    try:
        pending_escalations = await api_client.list_pending_escalations(MANAGER_SECRETS["MANAGER_TOKEN"])
    except api_client.BackendError as error:
        await cl.Message(content=f"Could not load the queue ({error.detail}).", actions=[refresh_action()]).send()
        return

    if not pending_escalations:
        await cl.Message(content="No tickets are waiting for review.", actions=[refresh_action()]).send()
        return

    queue_lines = [f"**{len(pending_escalations)} ticket(s) waiting for review:**", ""]
    review_actions = []
    for escalation in pending_escalations:
        queue_lines.append(
            f"- `{escalation['ticket_id']}` | {escalation['customer_id']} ({escalation['customer_tier']}) "
            f"| {escalation['reason']} | since {escalation['created_at']}"
        )
        review_actions.append(cl.Action(
            name="review_ticket",
            payload={"thread_id": escalation["thread_id"]},
            label=f"Review {escalation['ticket_id']}",
        ))
    review_actions.append(refresh_action())
    await cl.Message(content="\n".join(queue_lines), actions=review_actions).send()


def format_ticket_context(escalation: dict) -> str:
    payload = escalation["payload"]
    earlier_messages = payload.get("earlier_messages") or []
    earlier_text = "\n".join(f"> {earlier}" for earlier in earlier_messages) or "> (none)"
    return (
        f"### Ticket {escalation['ticket_id']}\n"
        f"- Customer: {payload.get('customer_id')} ({payload.get('customer_tier')})\n"
        f"- Category: {payload.get('category')} | Priority: {payload.get('priority')} | "
        f"Confidence: {float(payload.get('classification_confidence', 0)):.2f}\n"
        f"- Why it is here: {payload.get('escalation_reason')}\n\n"
        f"**Customer message (PII redacted):**\n> {payload.get('redacted_text')}\n\n"
        f"**Earlier messages in this chat:**\n{earlier_text}\n\n"
        f"<details><summary>Raw interrupt payload</summary>\n\n```json\n{json.dumps(payload, indent=2)}\n```\n</details>"
    )


@cl.on_chat_start
async def start_console():
    await cl.Message(content="Welcome to the ShopSmart manager console.").send()
    await show_pending_queue()


@cl.on_message
async def handle_manager_message(message: cl.Message):
    await show_pending_queue()


@cl.action_callback("refresh_queue")
async def refresh_queue(action: cl.Action):
    await show_pending_queue()


@cl.action_callback("review_ticket")
async def review_ticket(action: cl.Action):
    thread_id = action.payload["thread_id"]
    manager_token = MANAGER_SECRETS["MANAGER_TOKEN"]
    try:
        escalation = await api_client.fetch_escalation(thread_id, manager_token)
    except api_client.BackendError as error:
        await cl.Message(content=f"This ticket is no longer pending ({error.detail}).").send()
        await show_pending_queue()
        return

    await cl.Message(content=format_ticket_context(escalation)).send()
    notes_answer = await cl.AskUserMessage(
        content="Type your notes for the customer reply (what to tell them and any goodwill offer). "
                "The formatter will turn your notes into a friendly reply.",
        timeout=NOTES_TIMEOUT_SECONDS,
    ).send()
    if not notes_answer or not notes_answer.get("output", "").strip():
        await cl.Message(content="No notes received; the ticket is still pending.").send()
        await show_pending_queue()
        return

    try:
        resume_result = await api_client.resume_escalation(thread_id, notes_answer["output"].strip(), manager_token)
    except api_client.BackendError as error:
        await cl.Message(content=f"Could not resume the ticket ({error.detail}).").send()
        return

    await cl.Message(
        content=f"Ticket {resume_result['ticket_id']} resolved. The customer will see this reply:\n\n"
                f"---\n{resume_result['reply']}"
    ).send()
    await show_pending_queue()
