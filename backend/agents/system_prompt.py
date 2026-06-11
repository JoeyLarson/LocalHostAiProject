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
import re
from functools import lru_cache
from pathlib import Path

# CLAUDE.md is dual-purpose: most of it briefs the *coding* agent (repo layout,
# build order, conventions) and is dead weight at runtime — yet it was being
# injected into every Planner/Writer call (~2k tokens of prefill each). We
# extract only the runtime-relevant "## Agent Behavior" section. Falls back to
# the whole file if that heading is ever renamed/removed.
_RUNTIME_HEADING = re.compile(r"^##\s+Agent Behavior", re.MULTILINE)
_NEXT_H2 = re.compile(r"^##\s+", re.MULTILINE)


def _runtime_section(md: str) -> str:
    """Return just the Agent Behavior section of CLAUDE.md (or the whole file)."""
    start = _RUNTIME_HEADING.search(md)
    if not start:
        return md
    after = md[start.end():]
    nxt = _NEXT_H2.search(after)
    section = md[start.start(): start.end() + nxt.start()] if nxt else md[start.start():]
    return section.strip()


def _resolve_path() -> Path:
    override = os.environ.get("CLAUDE_MD_PATH")
    if override:
        return Path(override)
    # agents/ -> backend/ -> repo root
    return Path(__file__).resolve().parents[2] / "CLAUDE.md"


@lru_cache(maxsize=1)
def load_base_prompt() -> str:
    """Return the runtime agent-behavior section of CLAUDE.md as the base prompt.

    Only the "## Agent Behavior" section is relevant to the Planner/Writer at
    runtime; the rest is coding-agent docs. Trimming it cuts ~2k tokens of
    prefill off every model call. Still sourced from CLAUDE.md (single source of
    truth)."""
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
    return _runtime_section(text)


def reload_base_prompt() -> None:
    """Clear the cached prompt so the next load re-reads CLAUDE.md from disk.

    Mainly useful for tests that point CLAUDE_MD_PATH at a fixture."""
    load_base_prompt.cache_clear()
