"""
Small SQLite store for the backend's own records (data/support.db).

Tables:
  sessions     one row per chat thread: which customer owns which thread_id
  turns        customer messages and assistant replies, for GET /sessions/{id}/messages
  escalations  the manager's queue: pending and resolved HITL reviews

Graph memory itself lives in the LangGraph checkpointer (data/checkpoints.db).
Every function opens its own short connection, so it is safe to call from the
worker threads FastAPI uses for synchronous endpoints.
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS sessions (
        thread_id   TEXT PRIMARY KEY,
        customer_id TEXT NOT NULL,
        created_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS turns (
        turn_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id   TEXT NOT NULL,
        role        TEXT NOT NULL,          -- 'customer' or 'assistant'
        text        TEXT NOT NULL,
        ticket_id   TEXT,
        created_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS escalations (
        ticket_id     TEXT PRIMARY KEY,
        thread_id     TEXT NOT NULL,
        customer_id   TEXT NOT NULL,
        customer_tier TEXT NOT NULL,
        reason        TEXT NOT NULL,
        payload_json  TEXT NOT NULL,        -- the interrupt() payload shown to the manager
        status        TEXT NOT NULL,        -- 'pending' or 'resolved'
        manager_notes TEXT,
        final_reply   TEXT,
        created_at    TEXT NOT NULL,
        resolved_at   TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS turns_by_thread ON turns (thread_id, turn_id)",
    "CREATE INDEX IF NOT EXISTS escalations_by_thread ON escalations (thread_id, status)",
]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def open_connection(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path, timeout=30)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_support_db(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_connection(database_path)) as connection, connection:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)


# ------------------------------------------------------------
# Sessions
# ------------------------------------------------------------
def get_session(database_path: Path, thread_id: str) -> dict | None:
    with closing(open_connection(database_path)) as connection:
        session_row = connection.execute(
            "SELECT * FROM sessions WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    return dict(session_row) if session_row else None


def create_session(database_path: Path, thread_id: str, customer_id: str) -> dict:
    with closing(open_connection(database_path)) as connection, connection:
        connection.execute(
            "INSERT OR IGNORE INTO sessions (thread_id, customer_id, created_at) VALUES (?, ?, ?)",
            (thread_id, customer_id, utc_timestamp()),
        )
    return get_session(database_path, thread_id)


# ------------------------------------------------------------
# Turns
# ------------------------------------------------------------
def add_turn(database_path: Path, thread_id: str, role: str, text: str, ticket_id: str | None = None) -> None:
    with closing(open_connection(database_path)) as connection, connection:
        connection.execute(
            "INSERT INTO turns (thread_id, role, text, ticket_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (thread_id, role, text, ticket_id, utc_timestamp()),
        )


def list_turns(database_path: Path, thread_id: str) -> list[dict]:
    with closing(open_connection(database_path)) as connection:
        turn_rows = connection.execute(
            "SELECT role, text, ticket_id, created_at FROM turns WHERE thread_id = ? ORDER BY turn_id",
            (thread_id,),
        ).fetchall()
    return [dict(turn_row) for turn_row in turn_rows]


# ------------------------------------------------------------
# Escalations
# ------------------------------------------------------------
def escalation_row_to_dict(escalation_row: sqlite3.Row) -> dict:
    escalation = dict(escalation_row)
    escalation["payload"] = json.loads(escalation.pop("payload_json"))
    return escalation


def add_escalation(
    database_path: Path,
    ticket_id: str,
    thread_id: str,
    customer_id: str,
    customer_tier: str,
    reason: str,
    interrupt_payload: dict,
) -> None:
    with closing(open_connection(database_path)) as connection, connection:
        connection.execute(
            """INSERT OR REPLACE INTO escalations
               (ticket_id, thread_id, customer_id, customer_tier, reason, payload_json, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (ticket_id, thread_id, customer_id, customer_tier, reason,
             json.dumps(interrupt_payload, default=str), utc_timestamp()),
        )


def get_pending_escalation(database_path: Path, thread_id: str) -> dict | None:
    with closing(open_connection(database_path)) as connection:
        escalation_row = connection.execute(
            "SELECT * FROM escalations WHERE thread_id = ? AND status = 'pending' ORDER BY created_at DESC",
            (thread_id,),
        ).fetchone()
    return escalation_row_to_dict(escalation_row) if escalation_row else None


def get_latest_escalation(database_path: Path, thread_id: str) -> dict | None:
    with closing(open_connection(database_path)) as connection:
        escalation_row = connection.execute(
            "SELECT * FROM escalations WHERE thread_id = ? ORDER BY created_at DESC, rowid DESC",
            (thread_id,),
        ).fetchone()
    return escalation_row_to_dict(escalation_row) if escalation_row else None


def list_pending_escalations(database_path: Path) -> list[dict]:
    with closing(open_connection(database_path)) as connection:
        escalation_rows = connection.execute(
            "SELECT * FROM escalations WHERE status = 'pending' ORDER BY created_at"
        ).fetchall()
    return [escalation_row_to_dict(escalation_row) for escalation_row in escalation_rows]


def mark_escalation_resolved(database_path: Path, ticket_id: str, manager_notes: str, final_reply: str) -> None:
    with closing(open_connection(database_path)) as connection, connection:
        connection.execute(
            """UPDATE escalations
               SET status = 'resolved', manager_notes = ?, final_reply = ?, resolved_at = ?
               WHERE ticket_id = ?""",
            (manager_notes, final_reply, utc_timestamp(), ticket_id),
        )
