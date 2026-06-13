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
import json
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from agents import llm_client
from agents import orchestrator
from agents import titler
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
    """Make a short chat title from the first user message (whitespace-collapsed).

    This is the instant placeholder shown the moment a chat starts; an LLM-written
    title replaces it in the background (see _upgrade_title)."""
    text = " ".join(message.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def _upgrade_title(session_id: str, query: str, answer: str, placeholder: str) -> None:
    """Replace the derived placeholder with a concise LLM-written title.

    Best-effort and runs in the background AFTER the response, so it never adds to
    the user's perceived latency. The update is guarded to the known placeholder,
    so it won't clobber a title changed in the meantime; any failure is swallowed
    (the placeholder already stands)."""
    try:
        better = await titler.title(query, answer)
        if better and better != placeholder:
            await models.update_session_title(session_id, better, only_if=placeholder)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, background_tasks: BackgroundTasks) -> ChatResponse:
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be empty")

    # Ensure a session row exists before any child rows reference it.
    session_id = await models.get_or_create_session(req.session_id)
    # Prior turns (fetched BEFORE storing the current one) give the model
    # conversational memory so follow-ups like "how many moons does it have?"
    # resolve against earlier turns instead of starting cold.
    history = await models.get_history(session_id)
    is_first_turn = not history
    # Instant placeholder title from the first message (no-op on later turns); an
    # LLM-written title replaces it in the background below.
    placeholder = _derive_title(message)
    await models.set_session_title_if_empty(session_id, placeholder)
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

    # Upgrade the placeholder to an LLM-written title once, after responding.
    if is_first_turn:
        background_tasks.add_task(
            _upgrade_title, session_id, message, result.answer, placeholder
        )

    return ChatResponse(plan=result.plan, answer=result.answer, session_id=session_id)


def _ndjson(obj: dict) -> bytes:
    """Serialize one event as a newline-delimited JSON line."""
    return (json.dumps(obj) + "\n").encode("utf-8")


@app.post("/chat/stream")
async def chat_stream(req: ChatRequest):
    """Streaming variant of /chat: emits NDJSON pipeline events (plan, per-subtask
    progress, answer deltas) so the UI can render the run live. Persists the run +
    assistant turn at the end; on failure, streams an error and persists nothing."""
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be empty")

    session_id = await models.get_or_create_session(req.session_id)
    history = await models.get_history(session_id)
    is_first_turn = not history
    placeholder = _derive_title(message)
    await models.set_session_title_if_empty(session_id, placeholder)
    await models.add_message(session_id, "user", message)

    # Filled in by event_gen once the run finishes; read by the background title
    # upgrade, which runs after the stream is fully sent.
    final = {"answer": "", "ok": False}

    async def event_gen():
        yield _ndjson({"type": "session", "session_id": session_id})
        plan = None
        results_by_index: dict[int, dict] = {}
        answer_parts: list[str] = []
        duration_ms = None
        try:
            async for ev in orchestrator.run_stream(message, history=history):
                etype = ev["type"]
                if etype == "plan":
                    plan = ev["plan"]
                elif etype == "subtask_done":
                    results_by_index[ev["index"]] = {"task": ev["task"], "result": ev["result"]}
                elif etype == "answer_delta":
                    answer_parts.append(ev["text"])
                elif etype == "done":
                    duration_ms = ev.get("duration_ms")
                    continue  # persist first, then emit our own done below
                yield _ndjson(ev)
        except OrchestratorError as exc:
            # Surface cleanly; never persist a partial/failed run.
            yield _ndjson({"type": "error", "detail": str(exc)})
            return

        answer = "".join(answer_parts).strip()
        subtask_io = [results_by_index[i] for i in sorted(results_by_index)]
        await models.create_agent_run(
            session_id, message, plan=plan, subtask_io=subtask_io,
            answer=answer, duration_ms=duration_ms,
        )
        await models.add_message(session_id, "assistant", answer)
        final["answer"] = answer
        final["ok"] = True
        yield _ndjson({"type": "done", "session_id": session_id, "duration_ms": duration_ms})

    async def _maybe_upgrade_title() -> None:
        # Runs after the stream is fully delivered; only on a successful first turn.
        if is_first_turn and final["ok"]:
            await _upgrade_title(session_id, message, final["answer"], placeholder)

    return StreamingResponse(
        event_gen(),
        media_type="application/x-ndjson",
        background=BackgroundTask(_maybe_upgrade_title),
    )


@app.get("/sessions")
async def sessions() -> dict:
    return {"sessions": await models.list_sessions()}


@app.delete("/sessions")
async def delete_all_sessions() -> dict:
    return {"deleted": await models.delete_all_sessions()}


@app.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict:
    await models.delete_session(session_id)
    return {"deleted": session_id}


@app.get("/history/{session_id}")
async def history(session_id: str) -> dict:
    turns = await models.get_history(session_id)
    return {"session_id": session_id, "messages": turns}


@app.get("/runs/{session_id}")
async def runs(session_id: str) -> dict:
    """Agent runs for a session (plan, subtask I/O, timing) — for the inspector."""
    return {"runs": await models.list_agent_runs(session_id)}


@app.get("/health")
async def health() -> dict:
    db_ok, llm_ok = await asyncio.gather(models.ping(), llm_client.health())
    status = "ok" if (db_ok and llm_ok) else "degraded"
    return {"status": status, "checks": {"db": db_ok, "llm": llm_ok}}
