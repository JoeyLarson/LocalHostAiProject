"""
agents/answerer.py — the direct-answer role (simple-query fast path).

For a single-intent question the orchestrator skips plan -> fan-out -> write and
calls this once: the model answers the user directly in Markdown, using prior
conversation as context. Loads CLAUDE.md as the base system prompt with a
direct-answer suffix (mirrors planner.py / writer.py).

This trades the multi-stage pipeline for a single round-trip — the warm-latency
win for everyday questions (see orchestrator.is_simple_query). The orchestrator
decides WHEN to use it; this module only knows how to answer.
"""

from __future__ import annotations

from typing import Iterable, Mapping

from . import llm_client
from .conversation import format_history
from .system_prompt import load_base_prompt

_ANSWERER_SUFFIX = """\
---

## ROLE FOR THIS INVOCATION: DIRECT ANSWER

You are answering a single, self-contained user question in ONE step (no planning
or subtasks). Answer directly, accurately, and concisely in Markdown, formatted
for rendering in a browser UI.

If a "Conversation so far" section is given, use it to resolve references (it,
they, that, the previous one) and stay coherent with what was already said. Do
not invent facts. Output only the answer — no preamble describing what you are
doing.
"""


def _system_prompt() -> str:
    return f"{load_base_prompt()}\n\n{_ANSWERER_SUFFIX}"


def build_answer_prompt(query: str, history: str = "") -> str:
    """Render the user-message payload for the direct answer (pure, no I/O)."""
    lines: list[str] = []
    if history:
        lines += ["Conversation so far:", history, ""]
    lines += ["User question:", query.strip(), "", "Answer in Markdown:"]
    return "\n".join(lines)


async def answer(
    query: str,
    *,
    history: Iterable[Mapping[str, str]] | None = None,
    max_tokens: int = 1024,
) -> str:
    """Answer a single-intent question in one model call."""
    if not query or not query.strip():
        raise ValueError("answerer.answer: query must be a non-empty string")
    prompt = build_answer_prompt(query, format_history(history))
    out = await llm_client.generate(
        prompt, system=_system_prompt(), max_tokens=max_tokens, temperature=0.3
    )
    return out.strip()


async def answer_stream(
    query: str,
    *,
    history: Iterable[Mapping[str, str]] | None = None,
    max_tokens: int = 1024,
):
    """Stream the single direct answer token-by-token (deltas)."""
    if not query or not query.strip():
        raise ValueError("answerer.answer_stream: query must be a non-empty string")
    prompt = build_answer_prompt(query, format_history(history))
    async for delta in llm_client.generate_stream(
        prompt, system=_system_prompt(), max_tokens=max_tokens, temperature=0.3
    ):
        yield delta
