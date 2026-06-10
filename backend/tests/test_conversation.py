"""Unit tests for agents/conversation.format_history (pure, no model)."""

from __future__ import annotations

from agents.conversation import format_history


def test_empty_or_none_returns_blank():
    assert format_history(None) == ""
    assert format_history([]) == ""


def test_formats_user_and_assistant_labels():
    out = format_history(
        [
            {"role": "user", "content": "Largest planet?"},
            {"role": "assistant", "content": "Jupiter."},
        ]
    )
    assert out == "User: Largest planet?\nAssistant: Jupiter."


def test_keeps_only_recent_turns():
    history = [{"role": "user", "content": f"m{i}"} for i in range(10)]
    out = format_history(history, max_turns=3)
    assert out == "User: m7\nUser: m8\nUser: m9"


def test_skips_blank_content():
    out = format_history(
        [
            {"role": "user", "content": "  "},
            {"role": "assistant", "content": "kept"},
        ]
    )
    assert out == "Assistant: kept"


def test_char_budget_keeps_most_recent():
    history = [
        {"role": "user", "content": "A" * 100},
        {"role": "assistant", "content": "B" * 100},
    ]
    out = format_history(history, max_chars=50)
    # Oldest turn is dropped to fit the budget; only the newest content survives.
    assert "A" not in out
    assert set(out) == {"B"}
    assert len(out) <= 50
