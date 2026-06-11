"""
agents/writer.py — the Writer role.

Synthesizes the original user query plus each subtask's result into a single
final Markdown answer via the local llama.cpp model. Loads CLAUDE.md as the base
system prompt and appends a Writer-specific suffix (ARCHITECTURE.md §2.4).

Input shape (produced by the orchestrator in build layer 7):
    query:   the original user query string
    results: an iterable of mappings, each with at least:
                 {"task": "<subtask>", "result": "<model output for it>"}

The Writer must not invent information beyond the subtask results
(CLAUDE.md "Writer behavior").
"""

from __future__ import annotations

from typing import Iterable, Mapping

from . import llm_client
from .conversation import format_history
from .system_prompt import load_base_prompt

_WRITER_SUFFIX = """\
---

## ROLE FOR THIS INVOCATION: WRITER

You are the Writer. You are given the original user query and the result of each
subtask. Synthesize them into a single, accurate final answer in Markdown,
formatted clearly for rendering in a browser UI.

Do not invent information that is not present in the subtask results. If the
results are insufficient to answer, say so plainly. Output only the final
answer — no preamble describing what you are doing.

If a "Conversation so far" section is given, use it only to keep the answer
coherent with what was already said (tone, references); still base facts on the
subtask results.
"""


def _system_prompt() -> str:
    return f"{load_base_prompt()}\n\n{_WRITER_SUFFIX}"


def build_writer_prompt(
    query: str,
    results: Iterable[Mapping[str, str]],
    history: str = "",
) -> str:
    """Render the user-message payload for the Writer.

    Pure function (no I/O) so the prompt assembly is unit-testable without the
    local model. `history` is a pre-formatted transcript (may be empty).
    """
    lines: list[str] = []
    if history:
        lines += ["Conversation so far:", history, ""]
    lines += [
        "Original user query:",
        query.strip(),
        "",
        "Subtask results:",
    ]
    have_any = False
    for i, item in enumerate(results, start=1):
        task = str(item.get("task", "")).strip()
        result = str(item.get("result", "")).strip()
        lines.append(f"{i}. Task: {task}")
        lines.append(f"   Result: {result}")
        have_any = True
    if not have_any:
        lines.append("(none)")
    lines.append("")
    lines.append(
        "Write the final answer in Markdown, using only the information above."
    )
    return "\n".join(lines)


async def write(
    query: str,
    results: Iterable[Mapping[str, str]],
    *,
    history: Iterable[Mapping[str, str]] | None = None,
    max_tokens: int = 1024,
) -> str:
    """Synthesize the final Markdown answer using the local model."""
    if not query or not query.strip():
        raise ValueError("writer.write: query must be a non-empty string")
    prompt = build_writer_prompt(query, results, format_history(history))
    answer = await llm_client.generate(
        prompt,
        system=_system_prompt(),
        max_tokens=max_tokens,
        temperature=0.3,
    )
    return answer.strip()


async def write_stream(
    query: str,
    results: Iterable[Mapping[str, str]],
    *,
    history: Iterable[Mapping[str, str]] | None = None,
    max_tokens: int = 1024,
):
    """Stream the final Markdown answer token-by-token (deltas)."""
    if not query or not query.strip():
        raise ValueError("writer.write_stream: query must be a non-empty string")
    prompt = build_writer_prompt(query, results, format_history(history))
    async for delta in llm_client.generate_stream(
        prompt,
        system=_system_prompt(),
        max_tokens=max_tokens,
        temperature=0.3,
    ):
        yield delta
