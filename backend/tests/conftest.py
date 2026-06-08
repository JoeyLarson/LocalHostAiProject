"""
Shared pytest fixtures + test wiring.

These tests run on the HOST machine (not inside Docker), so they connect to
PostgreSQL through the published host port and to the llama.cpp server on
localhost. Connection details are derived from the project's .env at runtime,
so whatever ports the developer set (e.g. POSTGRES_PORT=5433, llama.cpp on 8081)
are picked up automatically. Nothing here hardcodes them as the only option.
"""

from __future__ import annotations

import os

import pytest
import pytest_asyncio
from dotenv import find_dotenv, load_dotenv

# Load the project .env (searches upward from here) before anything reads env.
load_dotenv(find_dotenv())


def _host_database_url() -> str:
    """Build a host-side DATABASE_URL from POSTGRES_* env vars.

    Deliberately does NOT reuse the app's DATABASE_URL: that points at the
    Docker-internal 'db' host (e.g. postgresql://...@db:5432/...), which is
    unreachable from the host machine where these tests run. To override the
    test connection explicitly, set TEST_DATABASE_URL instead."""
    override = os.environ.get("TEST_DATABASE_URL")
    if override:
        return override
    user = os.environ.get("POSTGRES_USER", "admin")
    password = os.environ.get("POSTGRES_PASSWORD", "secret")
    db = os.environ.get("POSTGRES_DB", "aiapp")
    port = os.environ.get("POSTGRES_PORT", "5432")  # .env sets this to 5433
    return f"postgresql://{user}:{password}@localhost:{port}/{db}"


def _host_llm_base_url() -> str:
    """Base URL for the local llama.cpp server, as reached from the HOST.

    The app's LLM_BASE_URL targets host.docker.internal (for the backend
    container); from the host we use localhost. Override with TEST_LLM_BASE_URL."""
    override = os.environ.get("TEST_LLM_BASE_URL")
    if override:
        return override
    url = os.environ.get("LLM_BASE_URL")
    if url:
        return url.replace("host.docker.internal", "localhost")
    return "http://localhost:8081/v1"


# Point the modules' env-readers at the host-reachable endpoints for tests.
os.environ["DATABASE_URL"] = _host_database_url()
os.environ["LLM_BASE_URL"] = _host_llm_base_url()

from agents import llm_client  # noqa: E402  (import after env is set)
from db import models  # noqa: E402


@pytest_asyncio.fixture
async def pool():
    """Initialize the shared pool for a test and tear it down afterward."""
    await models.init_db_pool()
    try:
        yield models.get_pool()
    finally:
        await models.close_db_pool()


@pytest_asyncio.fixture
async def session_id(pool):
    """Provide a throwaway session id; cascade-delete it (and its children)
    when the test finishes."""
    sid = await models.create_session(title="pytest")
    try:
        yield sid
    finally:
        await models.delete_session(sid)


@pytest_asyncio.fixture
async def llm():
    """Provide the llm_client, skipping the test if the local llama.cpp server
    isn't reachable (it's a host-run prerequisite, not always up)."""
    if not await llm_client.health():
        await llm_client.close()
        pytest.skip("local llama.cpp server not reachable at LLM_BASE_URL")
    try:
        yield llm_client
    finally:
        await llm_client.close()
