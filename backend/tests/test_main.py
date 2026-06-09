"""
Tests for backend/main.py — the FastAPI HTTP surface.

Deterministic: the orchestrator and DB layer are monkeypatched, so these run
with no local model and no database. They exercise the wiring of each route —
request validation, session/persistence calls, the success and failure paths of
/chat (including the "never persist a partial run" rule), and the /health shape.

We drive the app with httpx's ASGITransport, which does not run the lifespan, so
the real DB pool is never opened — exactly what we want when the dependencies are
patched out.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import main
from agents.orchestrator import OrchestratorError, OrchestratorResult


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test")


# --------------------------------------------------------------------------- #
# POST /chat
# --------------------------------------------------------------------------- #
async def test_chat_success_persists_run_and_assistant_turn(monkeypatch):
    messages: list[tuple] = []
    runs: list[tuple] = []

    async def fake_get_or_create_session(session_id=None, title=None):
        return "sess-1"

    async def fake_add_message(session_id, role, content):
        messages.append((session_id, role, content))
        return len(messages)

    async def fake_create_agent_run(session_id, user_query, **kw):
        runs.append((session_id, user_query, kw))
        return 1

    async def fake_run(query, **kw):
        return OrchestratorResult(
            plan=[{"task": "t", "agent": "local"}],
            subtask_io=[{"task": "t", "result": "r"}],
            answer="hello world",
            duration_ms=5,
        )

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "add_message", fake_add_message)
    monkeypatch.setattr(main.models, "create_agent_run", fake_create_agent_run)
    monkeypatch.setattr(main.orchestrator, "run", fake_run)

    async with _client() as ac:
        resp = await ac.post("/chat", json={"message": "hi there"})

    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "plan": [{"task": "t", "agent": "local"}],
        "answer": "hello world",
        "session_id": "sess-1",
    }
    # A run was recorded, and both turns were stored in order (user, then assistant).
    assert len(runs) == 1
    assert [(role, content) for (_sid, role, content) in messages] == [
        ("user", "hi there"),
        ("assistant", "hello world"),
    ]


async def test_chat_failure_surfaces_error_and_persists_no_run(monkeypatch):
    messages: list[tuple] = []
    runs: list[tuple] = []

    async def fake_get_or_create_session(session_id=None, title=None):
        return "sess-2"

    async def fake_add_message(session_id, role, content):
        messages.append((session_id, role, content))
        return len(messages)

    async def fake_create_agent_run(session_id, user_query, **kw):
        runs.append((session_id, user_query, kw))
        return 1

    async def boom(query, **kw):
        raise OrchestratorError("agent pipeline failed: connection refused")

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "add_message", fake_add_message)
    monkeypatch.setattr(main.models, "create_agent_run", fake_create_agent_run)
    monkeypatch.setattr(main.orchestrator, "run", boom)

    async with _client() as ac:
        resp = await ac.post("/chat", json={"message": "hi"})

    assert resp.status_code == 503
    assert "connection refused" in resp.json()["detail"]
    # Never persist a partial run: no agent_run, no assistant turn (user turn only).
    assert runs == []
    assert [(role, content) for (_sid, role, content) in messages] == [("user", "hi")]


async def test_chat_passes_through_session_id(monkeypatch):
    seen = {}

    async def fake_get_or_create_session(session_id=None, title=None):
        seen["session_id"] = session_id
        return session_id or "new"

    async def fake_add_message(session_id, role, content):
        return 1

    async def fake_create_agent_run(session_id, user_query, **kw):
        return 1

    async def fake_run(query, **kw):
        return OrchestratorResult(plan=[], subtask_io=[], answer="a", duration_ms=1)

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "add_message", fake_add_message)
    monkeypatch.setattr(main.models, "create_agent_run", fake_create_agent_run)
    monkeypatch.setattr(main.orchestrator, "run", fake_run)

    async with _client() as ac:
        resp = await ac.post("/chat", json={"message": "hi", "session_id": "abc-123"})

    assert resp.status_code == 200
    assert seen["session_id"] == "abc-123"
    assert resp.json()["session_id"] == "abc-123"


async def test_chat_rejects_blank_message():
    async with _client() as ac:
        empty = await ac.post("/chat", json={"message": ""})       # fails min_length
        blank = await ac.post("/chat", json={"message": "   "})     # fails handler check
    assert empty.status_code == 422
    assert blank.status_code == 422


# --------------------------------------------------------------------------- #
# GET /history/{session_id}
# --------------------------------------------------------------------------- #
async def test_history_returns_turns(monkeypatch):
    async def fake_get_history(session_id):
        return [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]

    monkeypatch.setattr(main.models, "get_history", fake_get_history)

    async with _client() as ac:
        resp = await ac.get("/history/sess-xyz")

    assert resp.status_code == 200
    body = resp.json()
    assert body["session_id"] == "sess-xyz"
    assert body["messages"][0]["content"] == "hi"
    assert len(body["messages"]) == 2


# --------------------------------------------------------------------------- #
# GET /health
# --------------------------------------------------------------------------- #
async def test_health_ok_when_both_up(monkeypatch):
    async def db_ok():
        return True

    async def llm_ok():
        return True

    monkeypatch.setattr(main.models, "ping", db_ok)
    monkeypatch.setattr(main.llm_client, "health", llm_ok)

    async with _client() as ac:
        resp = await ac.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"db": True, "llm": True}}


async def test_health_degraded_when_llm_down(monkeypatch):
    async def db_ok():
        return True

    async def llm_down():
        return False

    monkeypatch.setattr(main.models, "ping", db_ok)
    monkeypatch.setattr(main.llm_client, "health", llm_down)

    async with _client() as ac:
        resp = await ac.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"] == {"db": True, "llm": False}
