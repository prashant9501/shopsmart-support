"""
Customer chat app (Chainlit), port 8000.

Run from the project root:
    chainlit run frontend/customer_app.py --host 127.0.0.1 --port 8000 -w     (development)

What makes the chat stateful:
  - Login: the username is the customer_id (e.g. CUST-0001), the password is CUSTOMER_DEMO_PASSWORD.
  - Data layer: Chainlit saves every chat in data/chainlit_customer.db, so the history
    sidebar works and a closed chat can be reopened (on_chat_resume).
  - The Chainlit thread id is used as the LangGraph thread_id, so a reopened chat
    continues with the same agent memory in the backend.
"""

import asyncio
import secrets
import sqlite3
from contextlib import closing

import chainlit as cl
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer

import api_client
from frontend_config import load_frontend_secrets, load_frontend_settings

FRONTEND_SETTINGS = load_frontend_settings()
CUSTOMER_SECRETS = load_frontend_secrets(["CUSTOMER_DEMO_PASSWORD", "CHAINLIT_AUTH_SECRET"])
CHAINLIT_DB_PATH = FRONTEND_SETTINGS["chainlit_db_path"]
POLL_INTERVAL_SECONDS = FRONTEND_SETTINGS["poll_interval_seconds"]

# Background polling tasks, one per open browser session (not stored in the user session,
# because a task object cannot be saved to the database).
polling_tasks: dict[str, asyncio.Task] = {}

# ------------------------------------------------------------
# Chat history database (Chainlit's SQLAlchemy data layer on SQLite)
# Chainlit does not create these tables itself, so we create them on start-up.
# ------------------------------------------------------------
CHAINLIT_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS users (
        "id" TEXT PRIMARY KEY,
        "identifier" TEXT NOT NULL UNIQUE,
        "metadata" TEXT NOT NULL,
        "createdAt" TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS threads (
        "id" TEXT PRIMARY KEY,
        "createdAt" TEXT,
        "name" TEXT,
        "userId" TEXT,
        "userIdentifier" TEXT,
        "tags" TEXT,
        "metadata" TEXT,
        FOREIGN KEY ("userId") REFERENCES users("id") ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS steps (
        "id" TEXT PRIMARY KEY,
        "name" TEXT NOT NULL,
        "type" TEXT NOT NULL,
        "threadId" TEXT NOT NULL,
        "parentId" TEXT,
        "command" TEXT,
        "modes" TEXT,
        "streaming" BOOLEAN NOT NULL,
        "waitForAnswer" BOOLEAN,
        "isError" BOOLEAN,
        "metadata" TEXT,
        "tags" TEXT,
        "input" TEXT,
        "output" TEXT,
        "createdAt" TEXT,
        "start" TEXT,
        "end" TEXT,
        "generation" TEXT,
        "showInput" TEXT,
        "defaultOpen" BOOLEAN,
        "autoCollapse" BOOLEAN,
        "language" TEXT,
        "icon" TEXT,
        FOREIGN KEY ("threadId") REFERENCES threads("id") ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS elements (
        "id" TEXT PRIMARY KEY,
        "threadId" TEXT,
        "type" TEXT,
        "url" TEXT,
        "chainlitKey" TEXT,
        "name" TEXT NOT NULL,
        "display" TEXT,
        "objectKey" TEXT,
        "size" TEXT,
        "page" INTEGER,
        "language" TEXT,
        "forId" TEXT,
        "mime" TEXT,
        "props" TEXT,
        "autoPlay" BOOLEAN,
        "playerConfig" TEXT,
        FOREIGN KEY ("threadId") REFERENCES threads("id") ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS feedbacks (
        "id" TEXT PRIMARY KEY,
        "forId" TEXT NOT NULL,
        "threadId" TEXT NOT NULL,
        "value" INTEGER NOT NULL,
        "comment" TEXT,
        FOREIGN KEY ("threadId") REFERENCES threads("id") ON DELETE CASCADE
    )""",
]


def ensure_chainlit_tables() -> None:
    CHAINLIT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(CHAINLIT_DB_PATH)) as connection, connection:
        for statement in CHAINLIT_SCHEMA_STATEMENTS:
            connection.execute(statement)


ensure_chainlit_tables()


@cl.data_layer
def build_data_layer():
    return SQLAlchemyDataLayer(conninfo=f"sqlite+aiosqlite:///{CHAINLIT_DB_PATH.as_posix()}")


# ------------------------------------------------------------
# Login: username = customer_id, password = CUSTOMER_DEMO_PASSWORD
# ------------------------------------------------------------
@cl.password_auth_callback
async def authenticate_customer(username: str, password: str):
    if not secrets.compare_digest(password, CUSTOMER_SECRETS["CUSTOMER_DEMO_PASSWORD"]):
        return None
    customer_id = username.strip().upper()
    customer_summary = await api_client.fetch_customer(customer_id)
    if customer_summary is None:
        return None
    return cl.User(
        identifier=customer_id,
        metadata={"role": "customer", "first_name": customer_summary["first_name"], "tier": customer_summary["tier"]},
    )


# ------------------------------------------------------------
# Helpers
# ------------------------------------------------------------
def current_customer_id() -> str:
    return cl.user_session.get("user").identifier


def format_route(route: dict) -> str:
    path_text = " -> ".join(route.get("path", []))
    return (
        f"Category: {route.get('category')} | Priority: {route.get('priority')} | "
        f"Confidence: {route.get('confidence', 0):.2f} | Needs review: {route.get('needs_escalation')}\n"
        f"Path: {path_text}"
    )


async def deliver_reviewed_reply(status: dict) -> None:
    await cl.Message(content=status["reply"], author="ShopSmart Support").send()
    cl.user_session.set("awaiting_ticket_id", None)


async def poll_until_reviewed(session_id: str, thread_id: str, awaiting_ticket_id: str) -> None:
    """Check the backend every few seconds until the manager's reply is ready."""
    try:
        while True:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            status = await api_client.fetch_session_status(thread_id)
            if status["status"] == "answered" and status["ticket_id"] == awaiting_ticket_id:
                await deliver_reviewed_reply(status)
                return
            if status["status"] == "idle":
                return
    except asyncio.CancelledError:
        pass
    except api_client.BackendError:
        pass  # the backend may be restarting; the reply is shown on the next visit
    finally:
        polling_tasks.pop(session_id, None)


def start_polling(thread_id: str, awaiting_ticket_id: str) -> None:
    session_id = cl.context.session.id
    existing_task = polling_tasks.get(session_id)
    if existing_task and not existing_task.done():
        return
    polling_tasks[session_id] = asyncio.create_task(
        poll_until_reviewed(session_id, thread_id, awaiting_ticket_id)
    )


async def sync_with_backend(thread_id: str) -> None:
    """After opening or reopening a chat: pick up a reply that arrived while away, or keep waiting."""
    awaiting_ticket_id = cl.user_session.get("awaiting_ticket_id")
    status = await api_client.fetch_session_status(thread_id)
    if status["status"] == "pending_review":
        cl.user_session.set("awaiting_ticket_id", status["ticket_id"])
        await cl.Message(content="A support manager is still reviewing your request. The reply will appear here.").send()
        start_polling(thread_id, status["ticket_id"])
    elif status["status"] == "answered" and awaiting_ticket_id and status["ticket_id"] == awaiting_ticket_id:
        await deliver_reviewed_reply(status)


# ------------------------------------------------------------
# Chat lifecycle
# ------------------------------------------------------------
@cl.on_chat_start
async def start_chat():
    customer_id = current_customer_id()
    thread_id = cl.context.session.thread_id
    try:
        session = await api_client.start_session(customer_id, thread_id)
    except api_client.BackendError as error:
        await cl.Message(content=f"Sorry, the support service is not available right now ({error.detail}).").send()
        return
    cl.user_session.set("customer_id", customer_id)
    cl.user_session.set("thread_id", session["thread_id"])
    cl.user_session.set("awaiting_ticket_id", None)
    await cl.Message(
        content=f"Hi {session['first_name']}! I'm the ShopSmart support assistant. "
                "Ask me about an order, a return, a charge or a product."
    ).send()


@cl.on_chat_resume
async def resume_chat(thread: dict):
    customer_id = current_customer_id()
    thread_id = thread["id"]
    try:
        await api_client.start_session(customer_id, thread_id)   # idempotent: same thread, same customer
        cl.user_session.set("customer_id", customer_id)
        cl.user_session.set("thread_id", thread_id)
        await sync_with_backend(thread_id)
    except api_client.BackendError as error:
        await cl.Message(content=f"Sorry, I could not reconnect this chat ({error.detail}).").send()


@cl.on_message
async def handle_message(message: cl.Message):
    thread_id = cl.user_session.get("thread_id")
    if not thread_id:
        await cl.Message(content="This chat is not connected to the support service. Please start a new chat.").send()
        return

    try:
        result = await api_client.send_customer_message(thread_id, message.content)
    except api_client.BackendError as error:
        if error.status_code == 409:
            await cl.Message(content="A support manager is reviewing your request. Please wait for their reply here.").send()
        else:
            await cl.Message(content=f"Sorry, something went wrong ({error.detail}). Please try again.").send()
        return

    async with cl.Step(name="How your request was routed", type="tool") as route_step:
        route_step.output = format_route(result["route"])

    await cl.Message(content=result["reply"], author="ShopSmart Support").send()

    if result["status"] == "pending_review":
        cl.user_session.set("awaiting_ticket_id", result["ticket_id"])
        start_polling(thread_id, result["ticket_id"])


@cl.on_chat_end
async def end_chat():
    polling_task = polling_tasks.pop(cl.context.session.id, None)
    if polling_task and not polling_task.done():
        polling_task.cancel()
