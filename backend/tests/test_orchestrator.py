"""
Tests for agents/orchestrator.py.

Two tiers:
  * Unit tests that isolate the orchestration WIRING by monkeypatching the three
    roles (planner.plan, llm_client.generate, writer.write). These are
    deterministic and need no local model — they verify stage chaining, parallel
    fan-out with order preservation, error wrapping, and input validation.
  * One live end-to-end probe gated by the `llm` fixture (skipped when the host
    llama.cpp server is down).
"""

from __future__ import annotations

import asyncio

import pytest

from agents import answerer, llm_client, orchestrator, planner, writer

# ---------------------------------------------------------------------------
# Unit tests — orchestration wiring (no local model required)
# ---------------------------------------------------------------------------


async def test_run_wires_plan_generate_write(monkeypatch):
    async def fake_plan(query, *, history=None, max_tokens=512):
        return [
            {"task": "task A", "agent": "local"},
            {"task": "task B", "agent": "local"},
        ]

    async def fake_generate(prompt, *, system=None, max_tokens=512, temperature=0.2):
        return f"result for {prompt}"

    async def fake_write(query, results, *, history=None, max_tokens=1024):
        joined = "; ".join(r["result"] for r in results)
        return f"FINAL({query}): {joined}"

    monkeypatch.setattr(planner, "plan", fake_plan)
    monkeypatch.setattr(llm_client, "generate", fake_generate)
    monkeypatch.setattr(writer, "write", fake_write)

    # Force the full pipeline — this test verifies plan -> fan-out -> write wiring.
    result = await orchestrator.run("my query", allow_fast_path=False)

    assert result.plan == [
        {"task": "task A", "agent": "local"},
        {"task": "task B", "agent": "local"},
    ]
    assert result.subtask_io == [
        {"task": "task A", "result": "result for task A"},
        {"task": "task B", "result": "result for task B"},
    ]
    assert result.answer == "FINAL(my query): result for task A; result for task B"
    assert isinstance(result.duration_ms, int) and result.duration_ms >= 0


async def test_subtasks_run_in_parallel_and_keep_order(monkeypatch):
    concurrency = {"current": 0, "max": 0}

    async def fake_plan(query, *, history=None, max_tokens=512):
        return [{"task": f"t{i}", "agent": "local"} for i in range(3)]

    async def fake_generate(prompt, *, system=None, max_tokens=512, temperature=0.2):
        concurrency["current"] += 1
        concurrency["max"] = max(concurrency["max"], concurrency["current"])
        # Yield so all three coroutines enter before any returns; earlier tasks
        # sleep longer to prove output order follows plan order, not finish order.
        await asyncio.sleep(0.05 if prompt == "t0" else 0.01)
        concurrency["current"] -= 1
        return f"r-{prompt}"

    async def fake_write(query, results, *, history=None, max_tokens=1024):
        return "ok"

    monkeypatch.setattr(planner, "plan", fake_plan)
    monkeypatch.setattr(llm_client, "generate", fake_generate)
    monkeypatch.setattr(writer, "write", fake_write)

    result = await orchestrator.run("q", allow_fast_path=False)

    # All three ran concurrently (fan-out), not one at a time.
    assert concurrency["max"] == 3
    # Order matches the plan even though t0 finished last.
    assert [io["task"] for io in result.subtask_io] == ["t0", "t1", "t2"]
    assert [io["result"] for io in result.subtask_io] == ["r-t0", "r-t1", "r-t2"]


async def test_run_forwards_history_to_planner_and_writer(monkeypatch):
    seen = {}
    prior = [{"role": "user", "content": "Largest planet?"},
             {"role": "assistant", "content": "Jupiter."}]

    async def fake_plan(query, *, history=None, max_tokens=512):
        seen["plan_history"] = history
        return [{"task": "t", "agent": "local"}]

    async def fake_generate(prompt, *, system=None, max_tokens=512, temperature=0.2):
        return "r"

    async def fake_write(query, results, *, history=None, max_tokens=1024):
        seen["write_history"] = history
        return "ok"

    monkeypatch.setattr(planner, "plan", fake_plan)
    monkeypatch.setattr(llm_client, "generate", fake_generate)
    monkeypatch.setattr(writer, "write", fake_write)

    await orchestrator.run(
        "How many moons does it have?", history=prior, allow_fast_path=False
    )

    assert seen["plan_history"] == prior
    assert seen["write_history"] == prior


async def test_run_stream_emits_pipeline_events(monkeypatch):
    async def fake_plan(query, *, history=None, max_tokens=512):
        return [{"task": "A", "agent": "local"}, {"task": "B", "agent": "local"}]

    async def fake_generate(prompt, *, system=None, max_tokens=512, temperature=0.2):
        return f"res:{prompt}"

    async def fake_write_stream(query, results, *, history=None, max_tokens=1024):
        for tok in ["Hello", " ", "world"]:
            yield tok

    monkeypatch.setattr(planner, "plan", fake_plan)
    monkeypatch.setattr(llm_client, "generate", fake_generate)
    monkeypatch.setattr(writer, "write_stream", fake_write_stream)

    events = [ev async for ev in orchestrator.run_stream("q", allow_fast_path=False)]
    types = [e["type"] for e in events]

    assert types[0] == "plan"
    assert next(e for e in events if e["type"] == "plan")["plan"] == [
        {"task": "A", "agent": "local"}, {"task": "B", "agent": "local"}
    ]
    assert types.count("subtask_start") == 2
    assert types.count("subtask_done") == 2
    deltas = [e["text"] for e in events if e["type"] == "answer_delta"]
    assert "".join(deltas) == "Hello world"
    assert types[-1] == "done"
    assert events[-1]["duration_ms"] >= 0


async def test_run_wraps_llm_failure_in_orchestrator_error(monkeypatch):
    async def fake_plan(query, *, history=None, max_tokens=512):
        return [{"task": "t", "agent": "local"}]

    async def boom(prompt, *, system=None, max_tokens=512, temperature=0.2):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(planner, "plan", fake_plan)
    monkeypatch.setattr(llm_client, "generate", boom)

    with pytest.raises(orchestrator.OrchestratorError) as exc:
        await orchestrator.run("q")
    assert "connection refused" in str(exc.value)


async def test_run_rejects_empty_query():
    with pytest.raises(ValueError):
        await orchestrator.run("   ")


# ---------------------------------------------------------------------------
# Simple-query fast path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "What is the capital of France?",
        "Who wrote Hamlet?",
        "Where is Mount Everest?",
    ],
)
def test_is_simple_query_true_for_short_questions(query):
    assert orchestrator.is_simple_query(query) is True


@pytest.mark.parametrize(
    "query",
    [
        "Define entropy",  # not a question (no '?')
        "Compare Python and Rust for web servers?",
        "List the planets and describe each?",
        "Explain step by step how a CPU works?",
        "What is X?\nAlso, what is Y?",  # multi-line / multi-question
        "word " * 30 + "?",  # too long
        # Real regressions from the UI: generative asks must show the full pipeline.
        "Draft a friendly launch announcement email for a new local-first AI app.",
        "Plan a 3-day trip to Tokyo with food, sights, and a rough daily budget.",
        "Can you write a short poem about the sea?",  # compose verb despite '?'
    ],
)
def test_is_simple_query_false_for_non_factual_or_multi_part(query):
    assert orchestrator.is_simple_query(query) is False


async def test_run_fast_path_skips_planner_and_writer(monkeypatch):
    called = {"plan": False, "write": False}

    async def fake_plan(*a, **k):
        called["plan"] = True
        return [{"task": "should not run", "agent": "local"}]

    async def fake_write(*a, **k):
        called["write"] = True
        return "should not run"

    async def fake_answer(query, *, history=None, max_tokens=1024):
        return f"direct: {query}"

    monkeypatch.setattr(planner, "plan", fake_plan)
    monkeypatch.setattr(writer, "write", fake_write)
    monkeypatch.setattr(answerer, "answer", fake_answer)

    result = await orchestrator.run("Who wrote Hamlet?")

    assert called == {"plan": False, "write": False}  # one-call path, no plan/write
    assert result.plan == [{"task": orchestrator._DIRECT_TASK, "agent": "local"}]
    assert result.subtask_io == [
        {"task": orchestrator._DIRECT_TASK, "result": "direct: Who wrote Hamlet?"}
    ]
    assert result.answer == "direct: Who wrote Hamlet?"


async def test_run_stream_fast_path_emits_single_step(monkeypatch):
    async def fake_answer_stream(query, *, history=None, max_tokens=1024):
        for tok in ["Shake", "speare"]:
            yield tok

    monkeypatch.setattr(answerer, "answer_stream", fake_answer_stream)

    events = [ev async for ev in orchestrator.run_stream("Who wrote Hamlet?")]
    types = [e["type"] for e in events]

    assert types == ["plan", "subtask_start", "answer_delta", "answer_delta", "subtask_done", "done"]
    plan_ev = events[0]
    assert plan_ev["plan"] == [{"task": orchestrator._DIRECT_TASK, "agent": "local"}]
    assert plan_ev.get("direct") is True
    assert "".join(e["text"] for e in events if e["type"] == "answer_delta") == "Shakespeare"
    # The completed step carries the full answer for the inspector/persistence.
    done_step = next(e for e in events if e["type"] == "subtask_done")
    assert done_step["result"] == "Shakespeare"


def test_result_as_dict_maps_to_agent_run_columns():
    r = orchestrator.OrchestratorResult(
        plan=[{"task": "t", "agent": "local"}],
        subtask_io=[{"task": "t", "result": "r"}],
        answer="a",
        duration_ms=12,
    )
    assert r.as_dict() == {
        "plan": [{"task": "t", "agent": "local"}],
        "subtask_io": [{"task": "t", "result": "r"}],
        "answer": "a",
        "duration_ms": 12,
    }


# ---------------------------------------------------------------------------
# Integration probe — full pipeline against the local llama.cpp server
# ---------------------------------------------------------------------------


async def test_run_end_to_end(llm):
    result = await orchestrator.run(
        "What is the capital of France?",
        plan_max_tokens=256,
        subtask_max_tokens=128,
        write_max_tokens=256,
        allow_fast_path=False,  # exercise the full plan -> fan-out -> write path
    )
    assert len(result.plan) >= 1
    assert len(result.subtask_io) == len(result.plan)
    assert result.answer.strip() != ""
    assert "Paris" in result.answer
    assert result.duration_ms > 0


async def test_run_fast_path_end_to_end(llm):
    """The simple-query fast path answers in one call and still returns a
    well-formed result (single direct step) with the right answer."""
    result = await orchestrator.run(
        "What is the capital of France?", write_max_tokens=256
    )
    assert result.plan == [{"task": orchestrator._DIRECT_TASK, "agent": "local"}]
    assert len(result.subtask_io) == 1
    assert "Paris" in result.answer
    assert result.duration_ms > 0
