"""
Tests for agents/planner.py.

Two tiers:
  * Unit tests for parse_plan() — pure, deterministic, always run. They cover the
    JSON-shaping robustness and the non-JSON fallback (ARCHITECTURE.md §10).
  * An integration probe for plan() — gated by the `llm` fixture, so it is
    skipped when the local llama.cpp server isn't reachable.
"""

from __future__ import annotations

from agents import planner

# ---------------------------------------------------------------------------
# parse_plan() — pure unit tests (no local model required)
# ---------------------------------------------------------------------------


def test_parse_clean_json_array():
    raw = '[{"task": "research X", "agent": "local"}, {"task": "summarize", "agent": "local"}]'
    plan = planner.parse_plan(raw, "irrelevant query")
    assert plan == [
        {"task": "research X", "agent": "local"},
        {"task": "summarize", "agent": "local"},
    ]


def test_parse_strips_markdown_code_fence():
    raw = '```json\n[{"task": "do the thing", "agent": "local"}]\n```'
    plan = planner.parse_plan(raw, "q")
    assert plan == [{"task": "do the thing", "agent": "local"}]


def test_parse_ignores_surrounding_prose():
    raw = 'Sure! Here is the plan:\n[{"task": "step one"}]\nHope that helps.'
    plan = planner.parse_plan(raw, "q")
    assert plan == [{"task": "step one", "agent": "local"}]


def test_parse_forces_agent_local():
    raw = '[{"task": "t", "agent": "cloud"}]'
    plan = planner.parse_plan(raw, "q")
    assert plan == [{"task": "t", "agent": "local"}]


def test_parse_accepts_bare_string_items():
    raw = '["first task", "second task"]'
    plan = planner.parse_plan(raw, "q")
    assert plan == [
        {"task": "first task", "agent": "local"},
        {"task": "second task", "agent": "local"},
    ]


def test_parse_unwraps_subtasks_object():
    raw = '{"subtasks": [{"task": "a"}, {"task": "b"}]}'
    plan = planner.parse_plan(raw, "q")
    assert plan == [
        {"task": "a", "agent": "local"},
        {"task": "b", "agent": "local"},
    ]


def test_parse_accepts_single_object():
    raw = '{"task": "only one", "agent": "local"}'
    plan = planner.parse_plan(raw, "q")
    assert plan == [{"task": "only one", "agent": "local"}]


def test_parse_malformed_json_falls_back_to_whole_query():
    raw = "this is not json at all"
    plan = planner.parse_plan(raw, "the original query")
    assert plan == [{"task": "the original query", "agent": "local"}]


def test_parse_empty_array_falls_back():
    plan = planner.parse_plan("[]", "fallback query")
    assert plan == [{"task": "fallback query", "agent": "local"}]


def test_parse_drops_junk_items_but_keeps_valid_ones():
    raw = '[{"task": "keep"}, {"nope": 1}, "", {"task": "  "}]'
    plan = planner.parse_plan(raw, "q")
    assert plan == [{"task": "keep", "agent": "local"}]


# ---------------------------------------------------------------------------
# _build_user_prompt() — history threading (pure)
# ---------------------------------------------------------------------------


def test_build_user_prompt_without_history_is_just_query():
    assert planner._build_user_prompt("hello", "") == "hello"


def test_build_user_prompt_includes_history_context():
    out = planner._build_user_prompt("How many moons?", "User: Largest planet?\nAssistant: Jupiter.")
    assert "Conversation so far:" in out
    assert "Jupiter." in out
    assert "Current request: How many moons?" in out


# ---------------------------------------------------------------------------
# plan() — integration probe (needs the local llama.cpp server)
# ---------------------------------------------------------------------------


async def test_plan_returns_valid_subtasks(llm):
    plan = await planner.plan(
        "Compare the populations of France and Germany and say which is larger.",
        max_tokens=256,
    )
    assert isinstance(plan, list)
    assert len(plan) >= 1
    for sub in plan:
        assert isinstance(sub["task"], str) and sub["task"].strip()
        assert sub["agent"] == "local"
