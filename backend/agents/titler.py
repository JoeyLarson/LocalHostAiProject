"""
agents/titler.py — generates a short, human-friendly chat title.

A tiny local-model call used to label a session in the sidebar. Unlike the
Planner/Writer it carries no CLAUDE.md persona — a focused instruction is enough,
and it runs as a background best-effort step so it never adds to the latency of
the user's answer. Callers fall back to a deterministic message-derived title if
this returns nothing (see main._derive_title / main._upgrade_title).
"""

from __future__ import annotations

from . import llm_client

_TITLE_SYSTEM = (
    "You write a short, specific title for a chat conversation, based on the "
    "user's first message (and the assistant's reply, if provided). Output ONLY "
    "the title: 3-6 words, headline-style capitalization, no surrounding quotes, "
    "no trailing punctuation, no markdown. Do not answer or explain the message — "
    "only name the topic."
)

_MAX_TITLE_CHARS = 60
_ANSWER_CONTEXT_CHARS = 400


def clean_title(raw: str, limit: int = _MAX_TITLE_CHARS) -> str:
    """Reduce a raw model response to a single tidy title line.

    Pure function (no I/O) so it's unit-testable. Handles the common ways a chat
    model dresses up a title — quotes, a leading "Title:", trailing period,
    surrounding markdown/backticks, multi-line output — and truncates to `limit`.
    Returns "" if nothing usable remains.
    """
    text = (raw or "").strip()
    if not text:
        return ""
    text = text.splitlines()[0].strip()  # first line only
    if text.lower().startswith("title:"):
        text = text[len("title:"):].strip()
    text = text.strip(" \t\"'`*").rstrip(".").strip()
    text = " ".join(text.split())  # collapse internal whitespace
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def build_title_prompt(query: str, answer: str = "") -> str:
    """Render the user-message payload for the titler (pure, no I/O)."""
    lines = ["User's first message:", query.strip()]
    answer = (answer or "").strip()
    if answer:
        lines += ["", "Assistant reply (for context):", answer[:_ANSWER_CONTEXT_CHARS]]
    lines += ["", "Title:"]
    return "\n".join(lines)


async def title(query: str, answer: str = "", *, max_tokens: int = 24) -> str:
    """Generate a concise chat title from the first message (+ optional answer).

    Returns "" if the query is empty or the model gives nothing usable, so the
    caller can fall back to a deterministic derived title. The low token budget
    keeps this cheap; temperature is low for stable, on-topic titles.
    """
    if not query or not query.strip():
        return ""
    prompt = build_title_prompt(query, answer)
    raw = await llm_client.generate(
        prompt, system=_TITLE_SYSTEM, max_tokens=max_tokens, temperature=0.3
    )
    return clean_title(raw)
