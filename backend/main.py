"""
backend/main.py — FastAPI app: the HTTP surface for the agent pipeline.

This is the only place HTTP lives (CLAUDE.md: keep HTTP in main.py, agent logic
in agents/). It wires the orchestrator (build layer 7) to the DB layer and the
browser:

  POST /chat               run the pipeline for one query, persist, return answer
  GET  /history/{id}       stored conversation turns for a session
  GET  /health             liveness; reports DB + local-LLM reachability

Lifecycle: the asyncpg pool is opened on startup (with a short retry loop so the
backend can boot slightly ahead of Postgres) and closed on shutdown.

Persistence rule (CLAUDE.md "Error handling"): on a pipeline failure we surface a
clean error and DO NOT write an agent_run — never persist a partial/failed run.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from agents import llm_client
from agents import orchestrator
from agents.orchestrator import OrchestratorError
from db import models


# --------------------------------------------------------------------------- #
# Lifespan: open/close the DB pool
# --------------------------------------------------------------------------- #
async def _init_db_with_retry(attempts: int = 10, delay: float = 1.5) -> None:
    """Open the pool, retrying briefly so we tolerate Postgres still booting."""
    last_exc: Optional[Exception] = None
    for _ in range(attempts):
        try:
            await models.init_db_pool()
            return
        except Exception as exc:  # connection refused while Postgres warms up
            last_exc = exc
            await asyncio.sleep(delay)
    raise RuntimeError(f"could not connect to the database: {last_exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await _init_db_with_retry()
    try:
        yield
    finally:
        await models.close_db_pool()
        await llm_client.close()


app = FastAPI(title="LocalHostAiProject", version="0.1.0", lifespan=lifespan)

# The frontend (nginx :8080) and backend (:3000) are different origins, so the
# browser needs CORS. Local-only stack: allow all by default, overridable via env.
_cors = os.environ.get("BACKEND_CORS_ORIGINS", "*")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if _cors == "*" else [o.strip() for o in _cors.split(",")],
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------- #
# Pydantic request/response models
# --------------------------------------------------------------------------- #
class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    session_id: Optional[str] = None


class ChatResponse(BaseModel):
    plan: list[dict]
    answer: str
    session_id: str


def _derive_title(message: str, limit: int = 60) -> str:
    """Make a short chat title from the first user message (whitespace-collapsed)."""
    text = " ".join(message.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be empty")

    # Ensure a session row exists before any child rows reference it.
    session_id = await models.get_or_create_session(req.session_id)
    # Prior turns (fetched BEFORE storing the current one) give the model
    # conversational memory so follow-ups like "how many moons does it have?"
    # resolve against earlier turns instead of starting cold.
    history = await models.get_history(session_id)
    # Auto-title the chat from its first message (no-op on later turns).
    await models.set_session_title_if_empty(session_id, _derive_title(message))
    await models.add_message(session_id, "user", message)

    # Run the agent pipeline. On failure: surface cleanly, persist NO agent_run.
    try:
        result = await orchestrator.run(message, history=history)
    except OrchestratorError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Success: persist the run (audit) and the assistant turn, then return.
    await models.create_agent_run(
        session_id,
        message,
        plan=result.plan,
        subtask_io=result.subtask_io,
        answer=result.answer,
        duration_ms=result.duration_ms,
    )
    await models.add_message(session_id, "assistant", result.answer)

    return ChatResponse(plan=result.plan, answer=result.answer, session_id=session_id)


@app.get("/sessions")
async def sessions() -> dict:
    return {"sessions": await models.list_sessions()}


@app.get("/history/{session_id}")
async def history(session_id: str) -> dict:
    turns = await models.get_history(session_id)
    return {"session_id": session_id, "messages": turns}


@app.get("/health")
async def health() -> dict:
    db_ok, llm_ok = await asyncio.gather(models.ping(), llm_client.health())
    status = "ok" if (db_ok and llm_ok) else "degraded"
    return {"status": status, "checks": {"db": db_ok, "llm": llm_ok}}
