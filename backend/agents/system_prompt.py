"""
agents/system_prompt.py — load CLAUDE.md as the agents' base system prompt.

Both the Planner and Writer inject CLAUDE.md at runtime and then append a
role-specific suffix (ARCHITECTURE.md §2.4; CLAUDE.md "Agent Behavior"). This
module locates, reads, and caches that file so both agents share one source of
truth for their base persona.

Location resolution (first hit wins):
  1. CLAUDE_MD_PATH env var — set this in Docker, where CLAUDE.md is mounted as
     a volume (ARCHITECTURE.md §9).
  2. The repo-root CLAUDE.md, found by walking up from this file
     (agents/ -> backend/ -> repo root).

The result is cached for the process lifetime, which matches the documented
behavior: the container "picks up edits on restart" rather than mid-run.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path


def _resolve_path() -> Path:
    override = os.environ.get("CLAUDE_MD_PATH")
    if override:
        return Path(override)
    # agents/ -> backend/ -> repo root
    return Path(__file__).resolve().parents[2] / "CLAUDE.md"


@lru_cache(maxsize=1)
def load_base_prompt() -> str:
    """Return CLAUDE.md's contents to use as the agents' base system prompt."""
    path = _resolve_path()
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(
            f"Could not read CLAUDE.md for the agent system prompt at {path}. "
            "Set CLAUDE_MD_PATH to its location (it is mounted as a volume in "
            "Docker)."
        ) from exc
    if not text:
        raise RuntimeError(f"CLAUDE.md at {path} is empty.")
    return text


def reload_base_prompt() -> None:
    """Clear the cached prompt so the next load re-reads CLAUDE.md from disk.

    Mainly useful for tests that point CLAUDE_MD_PATH at a fixture."""
    load_base_prompt.cache_clear()
