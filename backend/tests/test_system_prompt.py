"""Unit tests for the runtime system-prompt trimming (agents/system_prompt.py)."""

from __future__ import annotations

from agents import system_prompt


def test_runtime_section_extracts_only_agent_behavior():
    md = (
        "# Title\n\n## Stack\nstack stuff\n\n"
        "## Agent Behavior\nPlanner behavior here.\nWriter behavior here.\n\n"
        "## What NOT to Do\ndo not do x"
    )
    out = system_prompt._runtime_section(md)
    assert out.startswith("## Agent Behavior")
    assert "Planner behavior here." in out
    assert "Writer behavior here." in out
    assert "stack stuff" not in out        # earlier section dropped
    assert "do not do x" not in out        # later section dropped


def test_runtime_section_falls_back_to_whole_file():
    md = "# Title\n\n## Stack\nno agent-behavior heading here"
    assert system_prompt._runtime_section(md) == md


def test_load_base_prompt_trims_real_claude_md():
    system_prompt.reload_base_prompt()
    prompt = system_prompt.load_base_prompt()
    # Runtime content is present...
    assert "Planner" in prompt and "Writer" in prompt
    # ...but the coding-agent docs are trimmed out.
    assert "Build Order" not in prompt
    assert "Repository Layout" not in prompt
