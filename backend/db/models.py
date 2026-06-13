"""
db/models.py — asyncpg connection pool + all database queries.

This module is the ONLY place that talks to PostgreSQL. Per project conventions:
  - async/await throughout (no blocking I/O on the event loop)
  - a single shared connection pool (do not open raw connections elsewhere)
  - raw SQL via asyncpg (no ORM); the schema lives in db/init.sql
  - the connection string comes from the DATABASE_URL environment variable

Lifecycle: call init_db_pool() once at startup (FastAPI lifespan) and
close_db_pool() once at shutdown. Everything in between uses the shared pool.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Optional

import asyncpg

# Module-level singleton pool. None until init_db_pool() is called.
_pool: Optional[asyncpg.Pool] = None
# Guards pool creation so concurrent first callers can't each build a pool.
_pool_lock = asyncio.Lock()


# --------------------------------------------------------------------------- #
# Pool lifecycle
# --------------------------------------------------------------------------- #
def _database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Inside Docker use the 'db' service host; "
            "from the host machine use localhost with the mapped port."
        )
    return url


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Run for each new pooled connection: teach asyncpg to (de)serialize JSONB
    transparently, so we pass/receive plain Python dicts and lists for the
    `plan` and `subtask_io` columns instead of hand-encoding JSON strings."""
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )


async def init_db_pool(dsn: Optional[str] = None) -> asyncpg.Pool:
    """Create the shared pool (idempotent, concurrency-safe). Returns the pool."""
    global _pool
    if _pool is None:
        # Double-checked locking: the outer check avoids lock contention on the
        # common path; the inner check ensures only the first caller builds it.
        async with _pool_lock:
            if _pool is None:
                _pool = await asyncpg.create_pool(
                    dsn or _database_url(),
                    min_size=1,
                    max_size=10,
                    init=_init_connection,
                )
    return _pool


async def close_db_pool() -> None:
    """Close the shared pool, if open."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    """Return the shared pool, or raise if it hasn't been initialized."""
    if _pool is None:
        raise RuntimeError("DB pool not initialized; call init_db_pool() first.")
    return _pool


async def ping() -> bool:
    """True if the database answers a trivial query through the pool.

    Used by the /health endpoint. Returns False (never raises) if the pool isn't
    initialized or the database is unreachable, so health checks degrade
    gracefully instead of erroring."""
    try:
        return await get_pool().fetchval("SELECT 1") == 1
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #
async def create_session(title: Optional[str] = None) -> str:
    """Create a new conversation thread. The DB generates the UUID. Returns it."""
    pool = get_pool()
    row = await pool.fetchrow(
        "INSERT INTO sessions (title) VALUES ($1) RETURNING id",
        title,
    )
    return str(row["id"])


async def get_or_create_session(
    session_id: Optional[str] = None, title: Optional[str] = None
) -> str:
    """Mint a session if none is given; otherwise ensure a row exists for the
    given id (insert-if-missing). Mirrors the /chat request lifecycle: a session
    row must exist before any conversation/agent_run references it."""
    if session_id is None:
        return await create_session(title)
    pool = get_pool()
    await pool.execute(
        "INSERT INTO sessions (id, title) VALUES ($1::uuid, $2) "
        "ON CONFLICT (id) DO NOTHING",
        session_id,
        title,
    )
    return session_id


async def get_session(session_id: str) -> Optional[dict[str, Any]]:
    """Fetch a session row, or None if it doesn't exist."""
    pool = get_pool()
    row = await pool.fetchrow(
        "SELECT id, title, created_at, updated_at FROM sessions WHERE id = $1::uuid",
        session_id,
    )
    return dict(row) if row else None


async def delete_session(session_id: str) -> None:
    """Delete a session. ON DELETE CASCADE removes its conversations + runs."""
    pool = get_pool()
    await pool.execute("DELETE FROM sessions WHERE id = $1::uuid", session_id)


async def delete_all_sessions() -> int:
    """Delete every session (cascades to all conversations + runs). Returns the
    number of sessions deleted."""
    pool = get_pool()
    result = await pool.execute("DELETE FROM sessions")
    # asyncpg returns a status string like "DELETE 5".
    try:
        return int(result.split()[-1])
    except (ValueError, IndexError):
        return 0


async def list_sessions(limit: int = 100) -> list[dict[str, Any]]:
    """Return sessions for the chat switcher, most-recently-active first.

    Ordered by `updated_at` (bumped whenever a message is added), so the list
    mirrors recent activity. Empty sessions with no title still appear and the
    UI labels them 'Untitled'."""
    pool = get_pool()
    rows = await pool.fetch(
        "SELECT id, title, created_at, updated_at FROM sessions "
        "ORDER BY updated_at DESC LIMIT $1",
        limit,
    )
    return [dict(r) for r in rows]


async def set_session_title_if_empty(session_id: str, title: str) -> None:
    """Give a session a title only if it doesn't have one yet.

    Used to auto-title a chat from its first user message without clobbering the
    title on later turns. No-op if the session already has a title."""
    pool = get_pool()
    await pool.execute(
        "UPDATE sessions SET title = $2 WHERE id = $1::uuid AND title IS NULL",
        session_id,
        title,
    )


async def update_session_title(session_id: str, new_title: str, *, only_if: str) -> bool:
    """Replace a session's title, but only if it still equals `only_if`.

    Used to upgrade the cheap message-derived placeholder to an LLM-generated
    title in the background, without clobbering a title that changed in the
    meantime. Returns True if a row was updated."""
    pool = get_pool()
    result = await pool.execute(
        "UPDATE sessions SET title = $2 WHERE id = $1::uuid AND title = $3",
        session_id,
        new_title,
        only_if,
    )
    try:
        return int(result.split()[-1]) > 0
    except (ValueError, IndexError):
        return False


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #
async def add_message(session_id: str, role: str, content: str) -> int:
    """Append one message turn. `role` must be 'user' or 'assistant' (the DB
    enforces this via a CHECK constraint). Returns the new message id."""
    pool = get_pool()
    row = await pool.fetchrow(
        "INSERT INTO conversations (session_id, role, content) "
        "VALUES ($1::uuid, $2, $3) RETURNING id",
        session_id,
        role,
        content,
    )
    return row["id"]


async def get_history(session_id: str) -> list[dict[str, Any]]:
    """Return all message turns for a session in chronological order.

    Orders by `id` (the monotonic BIGSERIAL insertion sequence), not by
    `created_at`: within a session, insertion order IS conversation order, and
    `id` can never invert — whereas a wall-clock timestamp can go backwards under
    clock skew/NTP adjustment, which would scramble the transcript."""
    pool = get_pool()
    rows = await pool.fetch(
        "SELECT role, content, created_at FROM conversations "
        "WHERE session_id = $1::uuid ORDER BY id",
        session_id,
    )
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------- #
# agent_runs
# --------------------------------------------------------------------------- #
async def create_agent_run(
    session_id: str,
    user_query: str,
    *,
    plan: Optional[Any] = None,
    subtask_io: Optional[Any] = None,
    answer: Optional[str] = None,
    error: Optional[str] = None,
    duration_ms: Optional[int] = None,
) -> int:
    """Record one orchestrator invocation (audit/debug trail). `plan` and
    `subtask_io` accept plain Python objects (dict/list) — the JSONB codec
    serializes them. Returns the new run id."""
    pool = get_pool()
    row = await pool.fetchrow(
        "INSERT INTO agent_runs "
        "(session_id, user_query, plan, subtask_io, answer, error, duration_ms) "
        "VALUES ($1::uuid, $2, $3, $4, $5, $6, $7) RETURNING id",
        session_id,
        user_query,
        plan,
        subtask_io,
        answer,
        error,
        duration_ms,
    )
    return row["id"]


async def get_agent_run(run_id: int) -> Optional[dict[str, Any]]:
    """Fetch a single agent_run by id, or None. `plan`/`subtask_io` come back
    as parsed Python objects thanks to the JSONB codec."""
    pool = get_pool()
    row = await pool.fetchrow("SELECT * FROM agent_runs WHERE id = $1", run_id)
    return dict(row) if row else None


async def list_agent_runs(session_id: str) -> list[dict[str, Any]]:
    """Return a session's agent runs in chronological order, for the run
    inspector. The Nth run lines up with the Nth assistant turn. `plan` and
    `subtask_io` come back as parsed Python objects (JSONB codec)."""
    pool = get_pool()
    rows = await pool.fetch(
        "SELECT id, user_query, plan, subtask_io, answer, error, duration_ms, "
        "created_at FROM agent_runs WHERE session_id = $1::uuid ORDER BY id",
        session_id,
    )
    return [dict(r) for r in rows]
