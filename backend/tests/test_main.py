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

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import main
from agents.orchestrator import OrchestratorError, OrchestratorResult


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test")


async def _noop_title(session_id, title):
    return None


async def _empty_history(session_id):
    return []


@pytest.fixture(autouse=True)
def _stub_titler(monkeypatch):
    """Neutralize the background LLM title upgrade by default, so /chat tests stay
    hermetic (no local model, no DB). Tests that exercise titling override this."""
    async def _no_title(query, answer="", **kw):
        return ""

    monkeypatch.setattr(main.titler, "title", _no_title)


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
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "get_history", _empty_history)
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
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "get_history", _empty_history)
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


async def test_chat_auto_titles_from_first_message(monkeypatch):
    titles: list[tuple] = []

    async def fake_get_or_create_session(session_id=None, title=None):
        return "sess-t"

    async def fake_set_title(session_id, title):
        titles.append((session_id, title))

    async def fake_add_message(session_id, role, content):
        return 1

    async def fake_create_agent_run(session_id, user_query, **kw):
        return 1

    async def fake_run(query, **kw):
        return OrchestratorResult(plan=[], subtask_io=[], answer="a", duration_ms=1)

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "set_session_title_if_empty", fake_set_title)
    monkeypatch.setattr(main.models, "get_history", _empty_history)
    monkeypatch.setattr(main.models, "add_message", fake_add_message)
    monkeypatch.setattr(main.models, "create_agent_run", fake_create_agent_run)
    monkeypatch.setattr(main.orchestrator, "run", fake_run)

    async with _client() as ac:
        await ac.post("/chat", json={"message": "  Tell   me about\nllamas  "})

    assert titles == [("sess-t", "Tell me about llamas")]


async def test_chat_upgrades_title_in_background_on_first_turn(monkeypatch):
    upgrades: list[tuple] = []

    async def fake_get_or_create_session(session_id=None, title=None):
        return "sess-u"

    async def fake_run(query, **kw):
        return OrchestratorResult(plan=[], subtask_io=[], answer="Jupiter is the largest.", duration_ms=1)

    async def fake_title(query, answer="", **kw):
        return "Largest Planet"

    async def fake_update_title(session_id, new_title, *, only_if):
        upgrades.append((session_id, new_title, only_if))
        return True

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "get_history", _empty_history)
    monkeypatch.setattr(main.models, "add_message", lambda *a, **k: _async_one())
    monkeypatch.setattr(main.models, "create_agent_run", lambda *a, **k: _async_one())
    monkeypatch.setattr(main.orchestrator, "run", fake_run)
    monkeypatch.setattr(main.titler, "title", fake_title)
    monkeypatch.setattr(main.models, "update_session_title", fake_update_title)

    async with _client() as ac:
        await ac.post("/chat", json={"message": "What is the largest planet?"})

    # The background task replaced the derived placeholder, guarded to it.
    assert upgrades == [("sess-u", "Largest Planet", "What is the largest planet?")]


async def test_chat_does_not_upgrade_title_on_later_turns(monkeypatch):
    upgrades: list[tuple] = []

    async def fake_get_history(session_id):
        return [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "ok"}]

    async def fake_run(query, **kw):
        return OrchestratorResult(plan=[], subtask_io=[], answer="a", duration_ms=1)

    async def fake_title(query, answer="", **kw):
        return "Should Not Run"

    async def fake_update_title(session_id, new_title, *, only_if):
        upgrades.append((session_id, new_title, only_if))
        return True

    monkeypatch.setattr(main.models, "get_or_create_session", lambda *a, **k: _async_val("sess-l"))
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "get_history", fake_get_history)
    monkeypatch.setattr(main.models, "add_message", lambda *a, **k: _async_one())
    monkeypatch.setattr(main.models, "create_agent_run", lambda *a, **k: _async_one())
    monkeypatch.setattr(main.orchestrator, "run", fake_run)
    monkeypatch.setattr(main.titler, "title", fake_title)
    monkeypatch.setattr(main.models, "update_session_title", fake_update_title)

    async with _client() as ac:
        await ac.post("/chat", json={"message": "follow-up", "session_id": "sess-l"})

    assert upgrades == []  # not the first turn → no LLM title


async def test_chat_passes_prior_history_to_orchestrator(monkeypatch):
    captured = {}
    prior = [
        {"role": "user", "content": "Largest planet?"},
        {"role": "assistant", "content": "Jupiter."},
    ]

    async def fake_get_or_create_session(session_id=None, title=None):
        return "sess-h"

    async def fake_get_history(session_id):
        return prior

    async def fake_run(query, **kw):
        captured["history"] = kw.get("history")
        return OrchestratorResult(plan=[], subtask_io=[], answer="a", duration_ms=1)

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "get_history", fake_get_history)
    monkeypatch.setattr(main.models, "add_message", lambda *a, **k: _async_one())
    monkeypatch.setattr(main.models, "create_agent_run", lambda *a, **k: _async_one())
    monkeypatch.setattr(main.orchestrator, "run", fake_run)

    async with _client() as ac:
        await ac.post("/chat", json={"message": "How many moons does it have?", "session_id": "sess-h"})

    # The prior turns (fetched before the current one) reach the orchestrator.
    assert captured["history"] == prior


async def _async_one():
    return 1


def test_derive_title_collapses_and_truncates():
    assert main._derive_title("  hello   world\n") == "hello world"
    long = "word " * 40
    out = main._derive_title(long)
    assert len(out) <= 60 and out.endswith("…")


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
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "get_history", _empty_history)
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
# POST /chat/stream
# --------------------------------------------------------------------------- #
async def test_chat_stream_emits_events_and_persists(monkeypatch):
    saved = {"messages": []}

    async def fake_get_or_create_session(session_id=None, title=None):
        return "sess-s"

    async def fake_add_message(session_id, role, content):
        saved["messages"].append((role, content))
        return 1

    async def fake_create_agent_run(session_id, user_query, **kw):
        saved["run"] = kw
        return 1

    async def fake_run_stream(message, *, history=None):
        yield {"type": "plan", "plan": [{"task": "t", "agent": "local"}]}
        yield {"type": "subtask_start", "index": 0, "task": "t"}
        yield {"type": "subtask_done", "index": 0, "task": "t", "result": "r"}
        yield {"type": "answer_delta", "text": "Hi"}
        yield {"type": "answer_delta", "text": " there"}
        yield {"type": "done", "duration_ms": 12}

    monkeypatch.setattr(main.models, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(main.models, "get_history", _empty_history)
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "add_message", fake_add_message)
    monkeypatch.setattr(main.models, "create_agent_run", fake_create_agent_run)
    monkeypatch.setattr(main.orchestrator, "run_stream", fake_run_stream)

    async with _client() as ac:
        resp = await ac.post("/chat/stream", json={"message": "hello"})

    assert resp.status_code == 200
    events = [json.loads(ln) for ln in resp.text.splitlines() if ln.strip()]
    types = [e["type"] for e in events]
    assert types[0] == "session"
    assert "plan" in types and "subtask_done" in types
    assert types[-1] == "done"
    # Accumulated + persisted correctly.
    assert saved["run"]["answer"] == "Hi there"
    assert saved["run"]["plan"] == [{"task": "t", "agent": "local"}]
    assert saved["run"]["subtask_io"] == [{"task": "t", "result": "r"}]
    assert ("user", "hello") in saved["messages"]
    assert ("assistant", "Hi there") in saved["messages"]


async def test_chat_stream_error_persists_nothing(monkeypatch):
    saved = {"runs": 0, "messages": []}

    async def fake_add_message(session_id, role, content):
        saved["messages"].append((role, content))
        return 1

    async def fake_create_agent_run(session_id, user_query, **kw):
        saved["runs"] += 1
        return 1

    async def boom(message, *, history=None):
        yield {"type": "plan", "plan": []}
        raise OrchestratorError("agent pipeline failed: connection refused")

    monkeypatch.setattr(main.models, "get_or_create_session", lambda *a, **k: _async_val("s"))
    monkeypatch.setattr(main.models, "get_history", _empty_history)
    monkeypatch.setattr(main.models, "set_session_title_if_empty", _noop_title)
    monkeypatch.setattr(main.models, "add_message", fake_add_message)
    monkeypatch.setattr(main.models, "create_agent_run", fake_create_agent_run)
    monkeypatch.setattr(main.orchestrator, "run_stream", boom)

    async with _client() as ac:
        resp = await ac.post("/chat/stream", json={"message": "hi"})

    events = [json.loads(ln) for ln in resp.text.splitlines() if ln.strip()]
    types = [e["type"] for e in events]
    assert "error" in types
    # Never persist a partial/failed run; only the user turn was stored.
    assert saved["runs"] == 0
    assert saved["messages"] == [("user", "hi")]


async def _async_val(v):
    return v


# --------------------------------------------------------------------------- #
# GET /sessions
# --------------------------------------------------------------------------- #
async def test_sessions_lists_past_chats(monkeypatch):
    async def fake_list_sessions(limit=100):
        return [
            {"id": "s1", "title": "First chat", "updated_at": "2026-06-09T10:00:00Z"},
            {"id": "s2", "title": None, "updated_at": "2026-06-09T09:00:00Z"},
        ]

    monkeypatch.setattr(main.models, "list_sessions", fake_list_sessions)

    async with _client() as ac:
        resp = await ac.get("/sessions")

    assert resp.status_code == 200
    sessions = resp.json()["sessions"]
    assert len(sessions) == 2
    assert sessions[0]["title"] == "First chat"
    assert sessions[1]["title"] is None  # UI renders this as "Untitled"


async def test_delete_one_session(monkeypatch):
    deleted = []

    async def fake_delete(session_id):
        deleted.append(session_id)

    monkeypatch.setattr(main.models, "delete_session", fake_delete)

    async with _client() as ac:
        resp = await ac.delete("/sessions/abc-123")

    assert resp.status_code == 200
    assert resp.json()["deleted"] == "abc-123"
    assert deleted == ["abc-123"]


async def test_delete_all_sessions(monkeypatch):
    async def fake_delete_all():
        return 3

    monkeypatch.setattr(main.models, "delete_all_sessions", fake_delete_all)

    async with _client() as ac:
        resp = await ac.delete("/sessions")

    assert resp.status_code == 200
    assert resp.json()["deleted"] == 3


async def test_runs_returns_agent_runs(monkeypatch):
    async def fake_list_agent_runs(session_id):
        return [
            {"id": 1, "plan": [{"task": "t", "agent": "local"}],
             "subtask_io": [{"task": "t", "result": "r"}], "answer": "a", "duration_ms": 50},
        ]

    monkeypatch.setattr(main.models, "list_agent_runs", fake_list_agent_runs)

    async with _client() as ac:
        resp = await ac.get("/runs/sess-1")

    assert resp.status_code == 200
    runs = resp.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["subtask_io"] == [{"task": "t", "result": "r"}]
    assert runs[0]["duration_ms"] == 50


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
