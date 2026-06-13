"""
Tests for agents/titler.py — the pure title-cleaning + prompt-building logic.

No local model is exercised here; titler.title() (the network call) is covered
indirectly via the /chat background-upgrade tests in test_main.py.
"""

from __future__ import annotations

from agents import titler


def test_clean_title_strips_quotes_prefix_and_punctuation():
    assert titler.clean_title('"Largest Planet."') == "Largest Planet"
    assert titler.clean_title("Title: Largest Planet") == "Largest Planet"
    assert titler.clean_title("  `Largest Planet`  ") == "Largest Planet"


def test_clean_title_takes_first_line_and_collapses_whitespace():
    assert titler.clean_title("Largest   Planet\nextra rambling") == "Largest Planet"


def test_clean_title_empty_in_empty_out():
    assert titler.clean_title("") == ""
    assert titler.clean_title("   \n  ") == ""


def test_clean_title_truncates_to_limit():
    out = titler.clean_title("word " * 40)
    assert len(out) <= 60 and out.endswith("…")


def test_build_title_prompt_includes_answer_only_when_present():
    no_answer = titler.build_title_prompt("Tell me about llamas")
    assert "Assistant reply" not in no_answer
    with_answer = titler.build_title_prompt("Tell me about llamas", "Llamas are camelids.")
    assert "Assistant reply" in with_answer and "camelids" in with_answer
