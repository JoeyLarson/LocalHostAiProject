"""
agents/planner.py — the Planner role.

Decomposes a user query into a JSON array of independently executable subtasks
via the local llama.cpp model. Loads CLAUDE.md as the base system prompt and
appends a Planner-specific suffix (ARCHITECTURE.md §2.4).

Output contract (CLAUDE.md "Agent Behavior"):
    [{"task": "...", "agent": "local"}, ...]

Robustness: a small local model may wrap its JSON in markdown fences, prefix it
with prose, or return a single object instead of an array. We strip fences,
isolate the JSON, and coerce it into the contract. If parsing still fails we fall
back to treating the whole query as one subtask (ARCHITECTURE.md §10) — the
pipeline degrades instead of crashing.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping

from . import llm_client
from .conversation import format_history
from .system_prompt import load_base_prompt

_PLANNER_SUFFIX = """\
---

## ROLE FOR THIS INVOCATION: PLANNER

You are the Planner. Decompose the user's query into a small set of independently
executable subtasks for the local model.

If a "Conversation so far" section is given, use it to resolve references in the
current request — replace pronouns like "it", "they", "that", "the previous one"
with the concrete thing they refer to — so that every subtask is fully
self-contained and makes sense on its own without the conversation.

Output ONLY a valid JSON array. Each element must be an object of the exact form
{"task": "<concise, self-contained instruction>", "agent": "local"}.
Emit nothing before or after the array — no prose, no explanation, no markdown
code fences. Prefer 1-5 subtasks; a simple query may need only one.
"""

_AGENT = "local"

# Matches a whole-string ``` / ```json ... ``` code fence.
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9]*\s*(.*?)\s*```$", re.DOTALL)


def _system_prompt() -> str:
    return f"{load_base_prompt()}\n\n{_PLANNER_SUFFIX}"


def _strip_code_fences(text: str) -> str:
    """Remove a surrounding ```...``` / ```json ... ``` fence if present."""
    m = _FENCE_RE.match(text.strip())
    return m.group(1).strip() if m else text.strip()


def _isolate_json(text: str) -> str:
    """Best-effort slice out the first JSON array (or object) in the text.

    Prefers a top-level array; falls back to a top-level object so that a model
    which returned a single subtask or a {"subtasks": [...]} wrapper still parses.
    """
    a_start, a_end = text.find("["), text.rfind("]")
    if a_start != -1 and a_end > a_start:
        return text[a_start : a_end + 1]
    o_start, o_end = text.find("{"), text.rfind("}")
    if o_start != -1 and o_end > o_start:
        return text[o_start : o_end + 1]
    return text


def _fallback(query: str) -> list[dict[str, str]]:
    """Treat the whole query as a single subtask (ARCHITECTURE.md §10)."""
    return [{"task": query.strip(), "agent": _AGENT}]


def _normalize(items: list[Any], query: str) -> list[dict[str, str]]:
    """Coerce parsed items into the {"task","agent"} contract; drop junk.

    Accepts either objects with a "task" string or bare strings. Always forces
    agent="local" (the only runtime executor). Falls back if nothing survives.
    """
    out: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, dict):
            task = item.get("task")
            if isinstance(task, str) and task.strip():
                out.append({"task": task.strip(), "agent": _AGENT})
        elif isinstance(item, str) and item.strip():
            out.append({"task": item.strip(), "agent": _AGENT})
    return out or _fallback(query)


def parse_plan(raw: str, query: str) -> list[dict[str, str]]:
    """Parse the model's raw output into a subtask list, with safe fallback.

    Pure function (no I/O) so it is unit-testable without the local model.
    """
    candidate = _isolate_json(_strip_code_fences(raw))
    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        return _fallback(query)

    if isinstance(parsed, list):
        return _normalize(parsed, query)
    if isinstance(parsed, dict):
        # Some models wrap the array, e.g. {"subtasks": [...]}, or return a
        # single subtask object directly.
        for key in ("subtasks", "tasks", "plan", "steps"):
            if isinstance(parsed.get(key), list):
                return _normalize(parsed[key], query)
        return _normalize([parsed], query)
    return _fallback(query)


def _build_user_prompt(query: str, history: str) -> str:
    """Prepend bounded conversation context so the Planner can resolve references."""
    if history:
        return (
            f"Conversation so far:\n{history}\n\n"
            f"Current request: {query}"
        )
    return query


async def plan(
    query: str,
    *,
    history: Iterable[Mapping[str, str]] | None = None,
    max_tokens: int = 512,
) -> list[dict[str, str]]:
    """Decompose ``query`` into subtasks using the local model.

    `history` is prior conversation turns (db.models.get_history shape); when
    given, it is added as context so the Planner can dereference pronouns into
    self-contained subtasks. Returns a list of {"task","agent"} dicts; never
    raises on a bad model response (it falls back to a single subtask), but does
    raise on an empty query, which is a caller error.
    """
    if not query or not query.strip():
        raise ValueError("planner.plan: query must be a non-empty string")
    user_prompt = _build_user_prompt(query.strip(), format_history(history))
    raw = await llm_client.generate(
        user_prompt,
        system=_system_prompt(),
        max_tokens=max_tokens,
        temperature=0.0,
    )
    return parse_plan(raw, query)
