"""
Probe tests for agents/llm_client.py against the local llama.cpp server.

Integration tests: they require `llama-server` running on the host (the `llm`
fixture skips them if it isn't reachable). They verify the OpenAI-compatible
client can reach the server and get a real completion.
"""

from __future__ import annotations


async def test_health_reports_reachable(llm):
    assert await llm.health() is True


async def test_generate_returns_nonempty_text(llm):
    out = await llm.generate(
        "Reply with exactly one word: pong",
        max_tokens=16,
    )
    assert isinstance(out, str)
    assert out.strip() != ""


async def test_generate_respects_system_prompt(llm):
    # A tight instruction the small model can reliably follow.
    out = await llm.generate(
        "What is 2 + 2? Reply with only the number.",
        system="You are a calculator. Output only the final number, nothing else.",
        max_tokens=16,
        temperature=0.0,
    )
    assert "4" in out
