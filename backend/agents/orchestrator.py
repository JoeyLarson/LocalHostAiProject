"""
agents/orchestrator.py — the control flow that chains the agent roles.

Pure Python, no HTTP/ASGI (CLAUDE.md "Orchestrator"): this is testable as a
plain script and is what `POST /chat` (build layer 8) will call. The flow is
plan -> fan-out -> write (ARCHITECTURE.md §3):

    1. Planner  (local LLM) decomposes the query into subtasks.
    2. Generator(local LLM) executes every subtask. The requests are dispatched
       CONCURRENTLY via asyncio.gather, but a single-slot llama.cpp server decodes
       them SERIALLY on the GPU — gather overlaps the I/O, not the compute, so
       wall-clock is roughly the sum of the subtasks (real parallel decode needs
       llama-server's continuous batching, `--parallel N`; see ARCHITECTURE.md
       §2.5). Output order matches plan order regardless of finish order.
    3. Writer   (local LLM) synthesizes the subtask results into the answer.

It returns an `OrchestratorResult` whose fields map 1:1 onto the `agent_runs`
columns (plan, subtask_io, answer, duration_ms), so layer 8 can persist it
directly. On a hard failure (e.g. the local LLM is unreachable) it raises
`OrchestratorError` with a clean message and returns NOTHING partial — the
caller surfaces the error and must not persist a partial run
(CLAUDE.md "Error handling", ARCHITECTURE.md §10).
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict, dataclass

from . import answerer, llm_client, planner, writer

# The Generator role is just the local model executing one subtask. Unlike the
# Planner/Writer it has no CLAUDE.md persona to load — a short, focused
# instruction keeps each subtask answer self-contained.
_GENERATOR_SYSTEM = (
    "You are executing one subtask of a larger query. Answer the subtask "
    "directly, concisely, and factually. Do not restate the task; just provide "
    "its result."
)

# Label used for the single step of the simple-query fast path (below). It stands
# in for the plan/subtask so the persisted run + inspector stay well-formed.
_DIRECT_TASK = "Answer directly"

# Phrases that signal a multi-part / multi-step request — these always take the
# full plan -> fan-out -> write pipeline, never the one-call fast path.
_MULTI_PART_RE = re.compile(
    r"\b(compare|versus|vs|outline|enumerate|list|steps?|breakdown|"
    r"pros and cons|difference between|break (?:it |them )?down|"
    r"step[ -]by[ -]step)\b",
    re.IGNORECASE,
)

# Generative / compose asks ("draft an email", "plan a trip", "write a poem").
# These are single-intent but benefit from the visible plan -> fan-out -> write
# pipeline (and aren't quick factual lookups), so they skip the fast path.
_COMPOSE_RE = re.compile(
    r"\b(draft|write|compose|create|generate|plan|design|build|brainstorm|"
    r"summari[sz]e|rewrite|translate|make me|give me)\b",
    re.IGNORECASE,
)


def is_simple_query(query: str, *, max_words: int = 24) -> bool:
    """Heuristic: can this be answered in ONE model call, skipping plan/fan-out/write?

    Scoped to short, direct *questions* — the fast path is for quick factual
    lookups ("What is the capital of France?"), not generative work. So the query
    must end with "?", be a single short line with one question, and carry no
    multi-part or compose marker; everything else takes the full pipeline, which
    keeps the multi-agent decomposition visible. Conservative by design: a false
    negative only costs latency, a false positive risks a worse answer.
    """
    q = query.strip()
    if not q or "\n" in q:
        return False
    if not q.endswith("?"):  # fast path is for direct questions only
        return False
    if len(q.split()) > max_words:
        return False
    if q.count("?") > 1:  # multiple questions → likely multi-intent
        return False
    if _MULTI_PART_RE.search(q) or _COMPOSE_RE.search(q):
        return False
    return True


class OrchestratorError(RuntimeError):
    """Raised when the agent pipeline fails (e.g. local LLM unreachable)."""


@dataclass
class OrchestratorResult:
    """Outcome of one orchestrator run. Field names match `agent_runs` columns."""

    plan: list[dict[str, str]]
    subtask_io: list[dict[str, str]]
    answer: str
    duration_ms: int

    def as_dict(self) -> dict:
        return asdict(self)


async def _run_subtasks(
    plan: list[dict[str, str]], *, max_tokens: int
) -> list[dict[str, str]]:
    """Execute every subtask on the local model, fanning the requests out.

    asyncio.gather dispatches all subtask requests concurrently and preserves
    input order, so the returned subtask_io list lines up with `plan`
    index-for-index regardless of which finished first. This is request-level
    concurrency, not GPU parallelism: a single llama.cpp slot decodes them
    serially, so wall-clock is roughly their sum (see the module docstring).
    """

    async def _one(sub: dict[str, str]) -> dict[str, str]:
        result = await llm_client.generate(
            sub["task"],
            system=_GENERATOR_SYSTEM,
            max_tokens=max_tokens,
            temperature=0.2,
        )
        return {"task": sub["task"], "result": result}

    return list(await asyncio.gather(*(_one(s) for s in plan)))


async def run(
    query: str,
    *,
    history: list[dict[str, str]] | None = None,
    plan_max_tokens: int = 512,
    subtask_max_tokens: int = 512,
    write_max_tokens: int = 1024,
    allow_fast_path: bool = True,
) -> OrchestratorResult:
    """Run the pipeline for one user query.

    `history` is prior conversation turns (db.models.get_history shape). It is
    given to the Planner (to resolve references into self-contained subtasks) and
    the Writer (for a coherent follow-up answer); the per-subtask Generator stays
    stateless. Raises ValueError on an empty query (caller error) and
    OrchestratorError on any pipeline/LLM failure (so the caller can surface it
    cleanly without persisting a partial run).

    Fast path: when `allow_fast_path` and the query looks single-intent
    (is_simple_query), the model answers in ONE call — skipping plan/fan-out/write
    — to cut the warm latency. The result still maps onto the agent_run columns:
    a single `_DIRECT_TASK` step whose result is the answer.
    """
    if not query or not query.strip():
        raise ValueError("orchestrator.run: query must be a non-empty string")

    start = time.perf_counter()

    if allow_fast_path and is_simple_query(query):
        try:
            answer = await answerer.answer(
                query, history=history, max_tokens=write_max_tokens
            )
        except Exception as exc:
            raise OrchestratorError(f"agent pipeline failed: {exc}") from exc
        duration_ms = int((time.perf_counter() - start) * 1000)
        return OrchestratorResult(
            plan=[{"task": _DIRECT_TASK, "agent": "local"}],
            subtask_io=[{"task": _DIRECT_TASK, "result": answer}],
            answer=answer,
            duration_ms=duration_ms,
        )

    try:
        plan = await planner.plan(query, history=history, max_tokens=plan_max_tokens)
        subtask_io = await _run_subtasks(plan, max_tokens=subtask_max_tokens)
        answer = await writer.write(
            query, subtask_io, history=history, max_tokens=write_max_tokens
        )
    except Exception as exc:  # LLM connection refused / timeout / unexpected
        raise OrchestratorError(f"agent pipeline failed: {exc}") from exc

    duration_ms = int((time.perf_counter() - start) * 1000)
    return OrchestratorResult(
        plan=plan,
        subtask_io=subtask_io,
        answer=answer,
        duration_ms=duration_ms,
    )


async def _direct_stream(query, history, max_tokens, start):
    """Fast-path event stream: one direct-answer call, shaped as a single
    `_DIRECT_TASK` step so the UI pipeline + persisted run stay well-formed."""
    plan = [{"task": _DIRECT_TASK, "agent": "local"}]
    yield {"type": "plan", "plan": plan, "direct": True}
    yield {"type": "subtask_start", "index": 0, "task": _DIRECT_TASK}
    parts: list[str] = []
    try:
        async for delta in answerer.answer_stream(
            query, history=history, max_tokens=max_tokens
        ):
            parts.append(delta)
            yield {"type": "answer_delta", "text": delta}
    except Exception as exc:
        raise OrchestratorError(f"agent pipeline failed: {exc}") from exc
    answer = "".join(parts)
    # Emit the completed step AFTER the answer so the inspector/persistence
    # capture the same text the user saw stream in.
    yield {"type": "subtask_done", "index": 0, "task": _DIRECT_TASK, "result": answer}
    yield {"type": "done", "duration_ms": int((time.perf_counter() - start) * 1000)}


async def run_stream(
    query: str,
    *,
    history: list[dict[str, str]] | None = None,
    plan_max_tokens: int = 512,
    subtask_max_tokens: int = 512,
    write_max_tokens: int = 1024,
    allow_fast_path: bool = True,
):
    """Stream the pipeline as a sequence of event dicts, so the UI can show the
    plan, watch the subtasks run, and render the answer token-by-token.

    Event types yielded:
      {"type": "plan", "plan": [...]}
      {"type": "subtask_start", "index": i, "task": ...}
      {"type": "subtask_done", "index": i, "task": ..., "result": ...}
      {"type": "answer_delta", "text": ...}            (many)
      {"type": "done", "duration_ms": ...}

    Fast path (see run): a single-intent query is answered in one call and
    streamed as a lone `_DIRECT_TASK` step. Raises ValueError on empty query and
    OrchestratorError on any pipeline/LLM failure (the caller surfaces it and
    persists nothing partial).
    """
    if not query or not query.strip():
        raise ValueError("orchestrator.run_stream: query must be a non-empty string")

    start = time.perf_counter()

    if allow_fast_path and is_simple_query(query):
        async for ev in _direct_stream(query, history, write_max_tokens, start):
            yield ev
        return

    try:
        plan = await planner.plan(query, history=history, max_tokens=plan_max_tokens)
        yield {"type": "plan", "plan": plan}

        for i, sub in enumerate(plan):
            yield {"type": "subtask_start", "index": i, "task": sub["task"]}

        async def _one(i: int, sub: dict[str, str]):
            out = await llm_client.generate(
                sub["task"],
                system=_GENERATOR_SYSTEM,
                max_tokens=subtask_max_tokens,
                temperature=0.2,
            )
            return i, out

        results: list[dict[str, str] | None] = [None] * len(plan)
        tasks = [asyncio.create_task(_one(i, s)) for i, s in enumerate(plan)]
        try:
            for fut in asyncio.as_completed(tasks):
                i, out = await fut
                results[i] = {"task": plan[i]["task"], "result": out}
                yield {"type": "subtask_done", "index": i, "task": plan[i]["task"], "result": out}
        except Exception:
            for t in tasks:
                if not t.done():
                    t.cancel()
            raise

        subtask_io = [r for r in results if r is not None]
        async for delta in writer.write_stream(
            query, subtask_io, history=history, max_tokens=write_max_tokens
        ):
            yield {"type": "answer_delta", "text": delta}
    except Exception as exc:  # LLM connection refused / timeout / unexpected
        raise OrchestratorError(f"agent pipeline failed: {exc}") from exc

    duration_ms = int((time.perf_counter() - start) * 1000)
    yield {"type": "done", "duration_ms": duration_ms}
