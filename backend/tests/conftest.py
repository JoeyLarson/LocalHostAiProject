"""
Shared pytest fixtures + test DB wiring.

These tests run on the HOST machine (not inside Docker), so they connect to
PostgreSQL through the published host port. We derive DATABASE_URL from the
project's .env at runtime — so whatever POSTGRES_PORT the developer set
(e.g. 5433 to avoid a native-Postgres collision) is picked up automatically.
Nothing here hardcodes the port.
"""

from __future__ import annotations

import os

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


# Ensure models._database_url() resolves to the host connection for tests.
os.environ["DATABASE_URL"] = _host_database_url()

from db import models  # noqa: E402  (import after env is set)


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
