"""
agents/conversation.py — format prior conversation turns into a bounded
transcript the agents can use as context.

The local model has a fixed context window (e.g. 8192 tokens) and CLAUDE.md is
already injected as the system prompt, so we can't feed the *entire* history
forever. We keep a rolling window of the most recent turns, capped by a character
budget (a cheap proxy for tokens), newest kept.

Input is the list returned by db.models.get_history(): dicts with at least
"role" ("user" | "assistant") and "content".
"""

from __future__ import annotations

from typing import Iterable, Mapping

# Defaults: keep recent context useful but small relative to an 8K window.
_MAX_TURNS = 6
_MAX_CHARS = 1500


def format_history(
    history: Iterable[Mapping[str, str]] | None,
    *,
    max_turns: int = _MAX_TURNS,
    max_chars: int = _MAX_CHARS,
) -> str:
    """Render recent turns as a 'User:/Assistant:' transcript, or "" if none.

    Keeps the last `max_turns` turns, then trims from the front to fit
    `max_chars` so the most recent context always survives.
    """
    if not history:
        return ""

    turns = list(history)[-max_turns:]
    lines: list[str] = []
    for turn in turns:
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        label = "User" if turn.get("role") == "user" else "Assistant"
        lines.append(f"{label}: {content}")

    text = "\n".join(lines)
    if len(text) > max_chars:
        # Keep the most recent characters (drop oldest), aligned to a line start.
        text = text[-max_chars:]
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1 :]
    return text
