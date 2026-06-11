"""
Tests for db/models.py against a live PostgreSQL container.

These are integration tests: they exercise real queries and real schema
constraints (FK, CHECK, cascade, JSONB round-trip). The DB must be running
(`docker compose up -d db`). Connection is env-driven via conftest.
"""

from __future__ import annotations

import uuid

import asyncpg
import pytest

from db import models


async def test_create_session_returns_valid_uuid(pool):
    sid = await models.create_session(title="hello")
    try:
        # Returned value parses as a UUID and the row is fetchable.
        uuid.UUID(sid)
        row = await models.get_session(sid)
        assert row is not None
        assert row["title"] == "hello"
    finally:
        await models.delete_session(sid)


async def test_get_or_create_is_insert_if_missing(pool):
    # Passing a brand-new id creates the row; passing it again is a no-op.
    new_id = str(uuid.uuid4())
    returned = await models.get_or_create_session(new_id)
    try:
        assert returned == new_id
        assert await models.get_session(new_id) is not None
        # Second call must not raise (ON CONFLICT DO NOTHING).
        again = await models.get_or_create_session(new_id)
        assert again == new_id
    finally:
        await models.delete_session(new_id)


async def test_add_message_and_history_order(session_id):
    await models.add_message(session_id, "user", "first")
    await models.add_message(session_id, "assistant", "second")
    await models.add_message(session_id, "user", "third")

    history = await models.get_history(session_id)
    assert [(m["role"], m["content"]) for m in history] == [
        ("user", "first"),
        ("assistant", "second"),
        ("user", "third"),
    ]


async def test_adding_message_bumps_session_updated_at(session_id):
    before = (await models.get_session(session_id))["updated_at"]
    # add_message runs in a later transaction, so NOW() advances; the AFTER
    # INSERT trigger on conversations should bump the parent session.
    await models.add_message(session_id, "user", "ping")
    after = (await models.get_session(session_id))["updated_at"]
    assert after > before


async def test_fk_rejects_message_for_missing_session(pool):
    ghost = str(uuid.uuid4())  # no such session row
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await models.add_message(ghost, "user", "orphan")


async def test_check_rejects_invalid_role(session_id):
    with pytest.raises(asyncpg.CheckViolationError):
        await models.add_message(session_id, "robot", "nope")


async def test_agent_run_jsonb_roundtrip(session_id):
    plan = [{"task": "add", "agent": "vllm"}, {"task": "summarize", "agent": "vllm"}]
    subtask_io = {"add": {"in": "2+2", "out": "4"}}

    run_id = await models.create_agent_run(
        session_id,
        "what is 2+2 then summarize",
        plan=plan,
        subtask_io=subtask_io,
        answer="4",
        duration_ms=42,
    )
    run = await models.get_agent_run(run_id)
    assert run is not None
    # JSONB came back as native Python objects, not strings.
    assert run["plan"] == plan
    assert run["subtask_io"] == subtask_io
    assert run["answer"] == "4"
    assert run["duration_ms"] == 42
    assert run["error"] is None


async def test_set_session_title_if_empty_only_sets_once(session_id):
    # Session starts untitled (the session_id fixture passes title="pytest"),
    # so use a fresh untitled session to test the IS NULL guard.
    sid = await models.get_or_create_session(str(uuid.uuid4()))
    try:
        assert (await models.get_session(sid))["title"] is None
        await models.set_session_title_if_empty(sid, "First title")
        assert (await models.get_session(sid))["title"] == "First title"
        # Second call must NOT overwrite an existing title.
        await models.set_session_title_if_empty(sid, "Second title")
        assert (await models.get_session(sid))["title"] == "First title"
    finally:
        await models.delete_session(sid)


async def test_list_sessions_returns_recent_first(pool):
    a = await models.create_session(title="alpha")
    b = await models.create_session(title="beta")
    try:
        # Bump alpha's updated_at so it sorts ahead of beta.
        await models.add_message(a, "user", "touch")
        listed = await models.list_sessions(limit=100)
        ids = [str(row["id"]) for row in listed]
        assert str(a) in ids and str(b) in ids
        # Most-recently-updated first: alpha (just touched) precedes beta.
        assert ids.index(str(a)) < ids.index(str(b))
        # Rows carry the fields the UI needs.
        assert {"id", "title", "created_at", "updated_at"} <= set(listed[0].keys())
    finally:
        await models.delete_session(a)
        await models.delete_session(b)


async def test_list_agent_runs_in_order(session_id):
    r1 = await models.create_agent_run(
        session_id, "q1", plan=[{"task": "a", "agent": "local"}],
        subtask_io=[{"task": "a", "result": "ra"}], answer="A", duration_ms=10,
    )
    r2 = await models.create_agent_run(
        session_id, "q2", plan=[{"task": "b", "agent": "local"}],
        subtask_io=[{"task": "b", "result": "rb"}], answer="B", duration_ms=20,
    )
    runs = await models.list_agent_runs(session_id)
    assert [r["id"] for r in runs] == [r1, r2]          # chronological
    assert runs[0]["subtask_io"] == [{"task": "a", "result": "ra"}]  # JSONB parsed
    assert runs[1]["answer"] == "B"


async def test_cascade_delete_removes_children(pool):
    sid = await models.create_session(title="cascade")
    try:
        await models.add_message(sid, "user", "x")
        await models.create_agent_run(sid, "q", plan=[{"task": "t", "agent": "vllm"}])
        assert len(await models.get_history(sid)) == 1
    finally:
        await models.delete_session(sid)

    # Children are gone with the parent.
    assert await models.get_session(sid) is None
    assert await models.get_history(sid) == []
