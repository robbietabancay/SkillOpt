"""Free local mode: $0.00, offline, honest about its limits."""

from __future__ import annotations

import json

import pytest

from skillopt.agents import Vesper, create_vesper, create_vesper_free
from skillopt.agents.free import FREE_MODEL_ID, free_local_transport, safe_calculate


def _messages(text: str):
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": text},
    ]


# ── Safe arithmetic ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("6*7", 42),
        ("6 × 7", 42),
        ("(3+4)*2", 14),
        ("10/4", 2.5),
        ("2**10", 1024),
        ("-5 + 3", -2),
        ("10 % 3", 1),
    ],
)
def test_safe_calculate(expression: str, expected) -> None:
    assert safe_calculate(expression) == expected


@pytest.mark.parametrize(
    "bad",
    ["__import__('os')", "1; 2", "x + 1", "open('file')", "[1, 2][0]"],
)
def test_safe_calculate_rejects_code(bad: str) -> None:
    # Never eval: names, calls, and subscripts are outside the whitelist.
    with pytest.raises(Exception):
        safe_calculate(bad)


# ── Free transport handlers ───────────────────────────────────────────────


def test_free_transport_answers_arithmetic_with_zero_cost() -> None:
    text, usage = free_local_transport(messages=_messages("What is 6*7?"))
    assert "6*7 = 42" in text
    assert "<answer>6*7 = 42</answer>" in text
    assert usage["total_tokens"] > 0


def test_free_transport_percentage_and_square_root() -> None:
    text, _ = free_local_transport(messages=_messages("What is 20% of 150?"))
    assert "20% of 150 = 30" in text
    text, _ = free_local_transport(messages=_messages("What is the square root of 144?"))
    assert "√144 = 12" in text
    text, _ = free_local_transport(messages=_messages("square root of -1"))
    assert "not real numbers" in text


def test_free_transport_conversions() -> None:
    text, _ = free_local_transport(messages=_messages("100 km to miles"))
    assert "62.1371" in text and "miles" in text
    text, _ = free_local_transport(messages=_messages("32 fahrenheit to celsius"))
    assert "0°C" in text


def test_free_transport_text_tools() -> None:
    text, _ = free_local_transport(messages=_messages("How many words in 'hello big world'?"))
    assert "3 words" in text
    text, _ = free_local_transport(messages=_messages("Reverse 'abc'"))
    assert "cba" in text


def test_free_transport_code_template() -> None:
    text, _ = free_local_transport(
        messages=_messages("Write a Python function to reverse a linked list")
    )
    assert "def reverse_linked_list" in text


def test_free_transport_knowledge_uses_the_registry() -> None:
    text, _ = free_local_transport(messages=_messages("What is the context window of Opus 5.6?"))
    assert "1,000,000" in text
    text, _ = free_local_transport(messages=_messages("What effort levels does Opus 5.6 have?"))
    assert "xhigh" in text


def test_free_transport_structured_returns_json() -> None:
    text, _ = free_local_transport(
        messages=_messages(
            "What is 2+3?\n\nRespond with a single JSON object only (no prose, "
            "no code fences). Include an \"answer\" field."
        )
    )
    parsed = json.loads(text)
    assert "2+3 = 5" in parsed["answer"]
    assert parsed["mode"] == "free"


def test_free_transport_fallback_is_honest_about_limits() -> None:
    text, _ = free_local_transport(
        messages=_messages("Design a distributed system for a billion users")
    )
    assert "free local mode" in text
    assert "$0.00" in text
    assert "will not pretend to be Opus 5.6" in text


# ── Free agent ────────────────────────────────────────────────────────────


def test_create_vesper_free_is_free_and_local() -> None:
    agent = create_vesper_free("target")
    assert isinstance(agent, Vesper)
    assert agent.model == FREE_MODEL_ID == "vesper-free-local"
    assert agent.free_local is True
    result = agent.run("What is 6*7?")
    assert result.answer == "6*7 = 42"
    assert result.free is True
    assert result.estimated_cost_usd == 0.0
    assert result.to_dict()["free"] is True


def test_free_agent_roles_keep_effort_parity() -> None:
    assert create_vesper_free("optimizer").effort == "high"
    assert create_vesper_free("target").effort == "medium"
    assert create_vesper_free("coding").effort == "high"
    with pytest.raises(ValueError, match="role"):
        create_vesper_free("nope")


def test_free_agent_supports_follow_up_and_reset() -> None:
    agent = create_vesper_free()
    first = agent.run("What is 2+2?")
    second = agent.follow_up("And 3+3?")
    assert first.answer == "2+2 = 4"
    assert second.answer == "3+3 = 6"
    assert second.turn == 2
    assert second.estimated_cost_usd == 0.0
    agent.reset()
    assert agent.turns_used == 0


def test_free_agent_rejects_disabled_thinking() -> None:
    with pytest.raises(ValueError, match="Opus 5.6"):
        create_vesper_free(effort="off")


def test_live_agent_is_not_free_by_default() -> None:
    # A live Vesper still reports Opus 5.6 and list-price estimates.
    def fake(**kwargs):
        return "ok", {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}

    result = create_vesper("target", transport=fake).run("Hi")
    assert result.free is False
    assert result.estimated_cost_usd == pytest.approx(10 * 4e-6 + 10 * 20e-6)
