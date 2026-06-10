"""
Tests for agents/writer.py.

Two tiers:
  * Unit tests for build_writer_prompt() — pure, deterministic, always run.
  * An integration probe for write() — gated by the `llm` fixture, so it is
    skipped when the local llama.cpp server isn't reachable.
"""

from __future__ import annotations

from agents import writer

# ---------------------------------------------------------------------------
# build_writer_prompt() — pure unit tests (no local model required)
# ---------------------------------------------------------------------------


def test_prompt_includes_query_and_each_result():
    prompt = writer.build_writer_prompt(
        "What is the capital of France?",
        [
            {"task": "find the capital", "result": "Paris"},
            {"task": "confirm spelling", "result": "P-a-r-i-s"},
        ],
    )
    assert "What is the capital of France?" in prompt
    assert "find the capital" in prompt
    assert "Paris" in prompt
    assert "confirm spelling" in prompt
    assert "P-a-r-i-s" in prompt


def test_prompt_numbers_results_in_order():
    prompt = writer.build_writer_prompt(
        "q",
        [{"task": "a", "result": "ra"}, {"task": "b", "result": "rb"}],
    )
    assert "1. Task: a" in prompt
    assert "2. Task: b" in prompt
    assert prompt.index("1. Task: a") < prompt.index("2. Task: b")


def test_prompt_includes_history_when_given():
    prompt = writer.build_writer_prompt(
        "How many moons?",
        [{"task": "moons of Jupiter", "result": "95"}],
        "User: Largest planet?\nAssistant: Jupiter.",
    )
    assert "Conversation so far:" in prompt
    assert "Jupiter." in prompt
    assert prompt.index("Conversation so far:") < prompt.index("Original user query:")


def test_prompt_omits_history_section_when_empty():
    prompt = writer.build_writer_prompt("q", [{"task": "t", "result": "r"}], "")
    assert "Conversation so far:" not in prompt


def test_prompt_handles_no_results():
    prompt = writer.build_writer_prompt("lonely query", [])
    assert "lonely query" in prompt
    assert "(none)" in prompt


def test_prompt_tolerates_missing_keys():
    # Should not raise on items lacking "task" or "result".
    prompt = writer.build_writer_prompt("q", [{"task": "only task"}, {"result": "only result"}])
    assert "only task" in prompt
    assert "only result" in prompt


# ---------------------------------------------------------------------------
# write() — integration probe (needs the local llama.cpp server)
# ---------------------------------------------------------------------------


async def test_write_synthesizes_answer(llm):
    answer = await writer.write(
        "What is the capital of France?",
        [{"task": "Identify the capital of France.", "result": "The capital of France is Paris."}],
        max_tokens=128,
    )
    assert isinstance(answer, str)
    assert answer.strip() != ""
    assert "Paris" in answer
