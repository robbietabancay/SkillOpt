"""Opus56Agent: conversation policy, guardrails, and parsing.

The transport is injected, so every test runs offline with a fake
model. The agent itself enforces the Opus 5.6 rules the transport
cannot: effort-only thinking control, frozen system prompt, and
immutable history.
"""

from __future__ import annotations

import copy
import json

import pytest

from skillopt.agents import (
    AGENT_NAME,
    Opus56Agent,
    Vesper,
    create_opus_5_6_agent,
    create_vesper,
)
from skillopt.agents.opus_5_6_agent import (
    AgentResult,
    Opus56AgentError,
    Opus56AgentParseError,
    extract_answer,
    extract_answer_tag,
    extract_json,
    main,
)
from skillopt.model.opus_5_6 import MODEL_ID


class FakeTransport:
    """Records calls and returns scripted (text, usage) responses."""

    def __init__(self, responses: list[str] | None = None) -> None:
        self.calls: list[dict] = []
        self._responses = list(responses or ["<answer>42</answer>"])
        self._index = 0

    def __call__(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        text = self._responses[min(self._index, len(self._responses) - 1)]
        self._index += 1
        return text, {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}


def make_agent(transport: FakeTransport, **kwargs) -> Opus56Agent:
    return Opus56Agent(transport=transport, skill="Test skill.", **kwargs)


def test_agent_is_named_vesper() -> None:
    # The product name is Vesper; Opus56Agent is a backwards-compatible alias.
    assert AGENT_NAME == "Vesper"
    assert Vesper is Opus56Agent
    assert create_vesper is create_opus_5_6_agent
    assert Vesper.for_target(transport=FakeTransport()).__class__ is Vesper


# ── Construction / validation ────────────────────────────────────────────


def test_agent_defaults_to_opus_5_6_medium() -> None:
    agent = Opus56Agent(transport=FakeTransport(), skill="S.")
    assert agent.model == MODEL_ID
    assert agent.effort == "medium"
    assert agent.max_output_tokens == 32_768


@pytest.mark.parametrize("spelling", ["opus-5.6", "claude-opus-5.6", "anthropic/claude-opus-5-6"])
def test_agent_canonicalises_friendly_model_names(spelling: str) -> None:
    agent = Opus56Agent(model=spelling, transport=FakeTransport(), skill="S.")
    assert agent.model == MODEL_ID


def test_agent_rejects_non_opus_models() -> None:
    with pytest.raises(ValueError, match="Opus 5.6"):
        Opus56Agent(model="claude-sonnet-4-6", transport=FakeTransport())


@pytest.mark.parametrize("bad_effort", ["off", "disabled", "ultra"])
def test_agent_rejects_effort_that_disables_thinking(bad_effort: str) -> None:
    with pytest.raises(ValueError, match="Opus 5.6"):
        make_agent(FakeTransport(), effort=bad_effort)


def test_agent_rejects_output_above_the_128k_ceiling() -> None:
    with pytest.raises(ValueError, match="128"):
        make_agent(FakeTransport(), max_output_tokens=128_001)


def test_agent_rejects_zero_max_turns() -> None:
    with pytest.raises(ValueError, match="max_turns"):
        make_agent(FakeTransport(), max_turns=0)


def test_factories_pick_role_efforts() -> None:
    assert Opus56Agent.for_optimizer(transport=FakeTransport()).effort == "high"
    assert Opus56Agent.for_target(transport=FakeTransport()).effort == "medium"
    assert Opus56Agent.for_coding(transport=FakeTransport()).effort == "high"
    assert create_opus_5_6_agent("optimizer", transport=FakeTransport()).stage == "optimizer"
    with pytest.raises(ValueError, match="role"):
        create_opus_5_6_agent("nope", transport=FakeTransport())


def test_high_end_factory_uses_xhigh_128k_and_25_turns() -> None:
    agent = Vesper.for_high_end(transport=FakeTransport(), skill="S.")
    assert agent.model == MODEL_ID
    assert agent.effort == "xhigh"
    assert agent.max_output_tokens == 128_000
    assert agent.max_turns == 25
    assert agent.stage == "high_end"
    # Explicit overrides still win over the profile defaults.
    custom = create_vesper("high_end", transport=FakeTransport(), effort="max", max_turns=3)
    assert custom.effort == "max"
    assert custom.max_turns == 3
    assert custom.max_output_tokens == 128_000


# ── Running / prompt construction ────────────────────────────────────────


def test_run_sends_frozen_system_prompt_and_task() -> None:
    transport = FakeTransport()
    agent = make_agent(transport)
    result = agent.run("What is 6*7?", context="Arithmetic.")
    assert result.answer == "42"
    assert result.text == "<answer>42</answer>"
    assert result.turn == 1
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["model"] == MODEL_ID
    assert call["reasoning_effort"] == "medium"
    assert call["max_completion_tokens"] == 32_768
    messages = call["messages"]
    assert messages[0]["role"] == "system"
    assert "Test skill." in messages[0]["content"]
    assert "always on" in messages[0]["content"]  # operating rules
    assert messages[1]["role"] == "user"
    assert "## Context\nArithmetic." in messages[1]["content"]
    assert "## Task\nWhat is 6*7?" in messages[1]["content"]


def test_result_reports_usage_and_estimated_cost() -> None:
    result = make_agent(FakeTransport()).run("Hi")
    assert result.prompt_tokens == 100
    assert result.completion_tokens == 50
    # 100 input + 50 output tokens at $4/$20 per MTok.
    assert result.estimated_cost_usd == pytest.approx(100 * 4e-6 + 50 * 20e-6)


def test_run_twice_without_reset_is_an_error() -> None:
    agent = make_agent(FakeTransport())
    agent.run("One")
    with pytest.raises(Opus56AgentError, match="follow_up"):
        agent.run("Two")


def test_follow_up_resends_full_history_verbatim() -> None:
    transport = FakeTransport(["first answer", "second answer"])
    agent = make_agent(transport)
    agent.run("First task")
    snapshot = agent.history
    agent.follow_up("And now?")
    second_messages = transport.calls[1]["messages"]
    # History the agent had before the follow-up is embedded unchanged.
    assert second_messages[1:-1] == snapshot
    assert second_messages[-1] == {"role": "user", "content": "And now?"}
    assert agent.turns_used == 2
    # The returned snapshot is a deep copy: mutating it cannot corrupt state.
    returned = agent.history
    returned[0]["content"] = "tampered"
    assert agent.history[0]["content"] != "tampered"


def test_follow_up_before_run_is_an_error() -> None:
    with pytest.raises(Opus56AgentError, match="run\\(\\) first"):
        make_agent(FakeTransport()).follow_up("Hi")


def test_max_turns_is_enforced() -> None:
    agent = make_agent(FakeTransport(), max_turns=1)
    agent.run("One")
    with pytest.raises(Opus56AgentError, match="turn limit"):
        agent.follow_up("Two")


def test_empty_message_is_refused() -> None:
    with pytest.raises(Opus56AgentError, match="empty"):
        make_agent(FakeTransport()).run("   ")


def test_transport_failure_surfaces_as_agent_error() -> None:
    def boom(**kwargs):
        raise RuntimeError("claude CLI exited with code 1")

    agent = Opus56Agent(transport=boom, skill="S.")
    with pytest.raises(Opus56AgentError, match="transport failed"):
        agent.run("Hi")
    assert agent.history == []  # failed turns are not recorded


def test_answer_convenience_returns_text() -> None:
    assert make_agent(FakeTransport()).answer("Hi") == "<answer>42</answer>"


# ── System prompt / skill immutability ───────────────────────────────────


def test_set_skill_before_first_turn_rebuilds_system_prompt() -> None:
    agent = make_agent(FakeTransport())
    agent.set_skill("Replacement skill.")
    assert "Replacement skill." in agent.system_prompt
    assert "Test skill." not in agent.system_prompt


def test_set_skill_after_first_turn_raises() -> None:
    agent = make_agent(FakeTransport())
    agent.run("Hi")
    with pytest.raises(Opus56AgentError, match="after the first turn"):
        agent.set_skill("Too late.")


def test_reset_clears_history_but_keeps_skill() -> None:
    agent = make_agent(FakeTransport())
    agent.run("Hi")
    agent.reset()
    assert agent.history == []
    assert agent.turns_used == 0
    assert "Test skill." in agent.system_prompt
    agent.run("Again")  # usable again after reset


def test_default_skill_loads_the_shipped_seed_skill() -> None:
    agent = Opus56Agent(transport=FakeTransport())
    assert "Working with Claude Opus 5.6" in agent.skill


def test_skill_path_loading() -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        skill_file = Path(tmp) / "skill.md"
        skill_file.write_text("# From file\n", encoding="utf-8")
        agent = Opus56Agent(transport=FakeTransport(), skill=skill_file)
    assert agent.skill.strip() == "# From file"


# ── Structured / answer parsing ──────────────────────────────────────────


def test_structured_run_parses_json_answer() -> None:
    transport = FakeTransport(['{"answer": "blue", "confidence": 0.9}'])
    result = make_agent(transport).run("Favourite colour?", structured=True)
    assert result.answer == "blue"
    # The JSON instruction is added to the user prompt, history stays clean.
    assert "single JSON object" in transport.calls[0]["messages"][-1]["content"]
    assert "single JSON object" not in agent_history_content(result)


def agent_history_content(result: AgentResult) -> str:
    return "\n".join(entry["content"] for entry in result.history)


def test_structured_run_with_fenced_json() -> None:
    transport = FakeTransport(['```json\n{"final_answer": "yes"}\n```'])
    result = make_agent(transport).run("OK?", structured=True)
    assert result.answer == "yes"


def test_structured_run_raises_on_non_json() -> None:
    transport = FakeTransport(["I refuse to format my answer."])
    with pytest.raises(Opus56AgentParseError):
        make_agent(transport).run("Hi", structured=True)


def test_extract_json_tolerates_leading_thinking_text() -> None:
    assert extract_json('thinking...\n{"answer": 1}') == {"answer": 1}
    assert extract_json('```\n[1, 2]\n```') == [1, 2]
    with pytest.raises(Opus56AgentParseError):
        extract_json("no json here")


def test_profile_and_summary_track_the_session() -> None:
    transport = FakeTransport(["first answer", "second answer"])
    agent = make_agent(transport)
    first = agent.run("First task")
    assert first.session_usage["prompt_tokens"] == 100
    assert first.session_cost_usd == pytest.approx(100 * 4e-6 + 50 * 20e-6)
    assert first.stage == "target" and first.elapsed_ms >= 0.0
    agent.follow_up("Second task")
    profile = agent.profile()
    assert profile["turns_used"] == 2
    assert profile["remaining_turns"] == 8
    assert profile["usage"]["total_tokens"] == 300
    assert profile["system_prompt_sha256"]
    summary = agent.session_summary()
    assert summary["turns"] == 2 and summary["first_task"] == "First task"
    assert summary["last_answer"] == "second answer"
    exported = agent.export_history()
    assert exported["profile"]["model"] == MODEL_ID
    assert len(exported["history"]) == 4
    agent.reset()
    assert agent.session_usage["total_tokens"] == 0
    assert agent.profile()["turns_used"] == 0


def test_verify_adds_an_evidence_instruction_but_keeps_history_clean() -> None:
    transport = FakeTransport(["checked and confirmed"])
    result = make_agent(transport).run("Do the thing", verify=True)
    assert result.verified is True
    assert "Verification required" in transport.calls[0]["messages"][-1]["content"]
    assert "Verification required" not in agent_history_content(result)


def test_structured_parse_failure_does_not_record_a_turn() -> None:
    agent = make_agent(FakeTransport(["not json at all"]))
    with pytest.raises(Opus56AgentParseError):
        agent.run("Hi", structured=True)
    assert agent.history == []
    assert agent.turns_used == 0


def test_extract_json_uses_the_second_fence_and_scans_past_prose() -> None:
    text = "thinking first\n```\nnot json\n```\nthen: {\"answer\": \"ok\"}\ntrailing"
    assert extract_json(text) == {"answer": "ok"}
    assert extract_answer(text, structured=True) == "ok"
    assert extract_answer("<ANSWER> 42 </ANSWER>", structured=False) == "42"
    assert extract_answer("plain text") is None


def test_extract_answer_tag_is_case_insensitive_and_attribute_tolerant() -> None:
    assert extract_answer_tag('<Answer id="1"> 42 </Answer>') == "42"


def test_extract_answer_tag() -> None:
    assert extract_answer_tag("<answer>42</answer>") == "42"
    assert extract_answer_tag("prefix <answer>\n 42 \n</answer> suffix") == "42"
    assert extract_answer_tag("plain text") is None


def test_result_to_dict_is_json_serialisable() -> None:
    payload = json.dumps(make_agent(FakeTransport()).run("Hi").to_dict())
    assert json.loads(payload)["answer"] == "42"


def test_high_end_command_runs_a_structured_multi_turn_task() -> None:
    """The high-end command: xhigh + 128K, structured first turn, then a
    follow-up that re-sends the first turn verbatim."""
    transport = FakeTransport(
        [
            '{"answer": "plan drafted", "steps": ["inspect", "implement", "verify"]}',
            "Plan revised: add a regression test before claiming success.",
        ]
    )
    agent = Vesper.for_high_end(transport=transport, skill="High-end skill.")
    first = agent.run(
        "Design and implement the fix end-to-end.",
        context="The failing test is in tests/test_example.py.",
        structured=True,
    )
    assert first.answer == "plan drafted"
    assert first.turn == 1
    assert first.effort == "xhigh"
    assert first.model == MODEL_ID
    first_call = transport.calls[0]
    assert first_call["reasoning_effort"] == "xhigh"
    assert first_call["max_completion_tokens"] == 128_000
    assert first_call["stage"] == "high_end"
    assert first_call["messages"][0]["content"].startswith("# System")
    assert "## Context\nThe failing test is in tests/test_example.py." in first_call["messages"][1]["content"]

    snapshot = agent.history
    second = agent.follow_up("Revise the plan: test first.")
    assert second.turn == 2
    assert second.text.startswith("Plan revised:")
    second_call = transport.calls[1]
    assert second_call["messages"][1:-1] == snapshot  # first turn echoed unchanged
    assert second_call["messages"][-1] == {
        "role": "user",
        "content": "Revise the plan: test first.",
    }
    assert second_call["reasoning_effort"] == "xhigh"
    assert second_call["max_completion_tokens"] == 128_000


# ── CLI ───────────────────────────────────────────────────────────────────


def test_cli_dry_run_prints_prompts_without_calling_the_model(capsys) -> None:
    # Exercised via main(); `python -m skillopt.agents` wraps the same function.
    rc = main(["--task", "Say hi", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "=== SYSTEM PROMPT ===" in out
    assert "=== USER PROMPT ===" in out
    assert "## Task\nSay hi" in out


def test_cli_rejects_invalid_effort() -> None:
    with pytest.raises(ValueError, match="Opus 5.6"):
        main(["--task", "Hi", "--effort", "off", "--dry-run"])


def test_cli_high_end_dry_run_shows_the_high_end_settings(capsys) -> None:
    rc = main(
        [
            "--task",
            "Fix the failing test end-to-end.",
            "--high-end",
            "--structured",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "model=claude-opus-5-6 effort=xhigh max_output_tokens=128000 max_turns=25 stage=high_end" in out
    assert "=== SYSTEM PROMPT ===" in out
    assert "## Task\nFix the failing test end-to-end." in out
