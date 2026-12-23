"""Claude Opus 5.6 support: registry, validation, presets, and wiring.

Opus 5.6 (``claude-opus-5-6``, released 2026-12-21) rejects several
settings SkillOpt's older Claude defaults use — manual thinking
budgets, disabled thinking, forced tool use, and output budgets over
128K tokens. These tests pin the behaviour that keeps Opus 5.6 runs
valid by construction, without needing a live Claude CLI or API key.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from skillopt.config import flatten_config, load_config
from skillopt.model import claude_backend, codex_harness
from skillopt.model.opus_5_6 import (
    BEDROCK_MODEL_ID,
    CONTEXT_WINDOW_TOKENS,
    HIGH_END_EFFORT,
    HIGH_END_MAX_OUTPUT_TOKENS,
    HIGH_END_MAX_TURNS,
    MAX_OUTPUT_TOKENS,
    MODEL_ID,
    capabilities,
    clamp_output_tokens,
    estimate_cost_usd,
    high_end_preset,
    is_opus_5_6,
    model_preset,
    normalize_effort,
    optimizer_preset,
    resolve_claude_model_id,
    target_preset,
    validate_opus_5_6_settings,
)

_ROOT = Path(__file__).resolve().parents[1]


# ── Identity / resolution ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "spelling",
    [
        "claude-opus-5-6",
        "claude-opus-5.6",
        "claude_opus_5_6",
        "opus-5.6",
        "opus_5_6",
        "opus-5-6",
        "anthropic/claude-opus-5-6",
        "Anthropic/Claude-Opus-5-6",
        "global.anthropic.claude-opus-5-6",
        "  claude-opus-5-6  ",
    ],
)
def test_is_opus_5_6_accepts_known_spellings(spelling: str) -> None:
    assert is_opus_5_6(spelling) is True


@pytest.mark.parametrize(
    "model",
    [
        "claude-sonnet-4-6",
        "claude-opus-5-5",
        "claude-opus-4-8",
        "claude-opus-5",
        "claude-opus-5-7",
        "opus-5",
        "gpt-5.5",
        "",
        None,
    ],
)
def test_is_opus_5_6_rejects_other_models(model) -> None:
    assert is_opus_5_6(model) is False


def test_resolve_claude_model_id_canonicalises_friendly_names() -> None:
    assert resolve_claude_model_id("opus-5.6") == MODEL_ID
    assert resolve_claude_model_id("claude-opus-5.6") == MODEL_ID
    assert resolve_claude_model_id("anthropic/claude-opus-5-6") == MODEL_ID
    assert resolve_claude_model_id(MODEL_ID) == MODEL_ID


def test_resolve_claude_model_id_preserves_bedrock_form() -> None:
    assert resolve_claude_model_id(BEDROCK_MODEL_ID) == BEDROCK_MODEL_ID


def test_resolve_claude_model_id_passes_other_models_through() -> None:
    assert resolve_claude_model_id("claude-sonnet-4-6") == "claude-sonnet-4-6"
    assert resolve_claude_model_id("anthropic/claude-opus-5-5") == "anthropic/claude-opus-5-5"
    assert resolve_claude_model_id("") == ""


# ── Effort / output limits ───────────────────────────────────────────────


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max", "HIGH", " xhigh "])
def test_normalize_effort_accepts_valid_levels(effort: str) -> None:
    assert normalize_effort(effort) == effort.strip().lower()


def test_normalize_effort_defaults_when_unset() -> None:
    assert normalize_effort(None) == "medium"
    assert normalize_effort("") == "medium"
    assert normalize_effort(None, default="high") == "high"


@pytest.mark.parametrize("bad", ["off", "none", "disabled", "ultra", "turbo"])
def test_normalize_effort_rejects_off_and_unknown(bad: str) -> None:
    # Thinking cannot be disabled on Opus 5.6; this must fail loudly
    # instead of silently running at the wrong depth.
    with pytest.raises(ValueError, match="Opus 5.6"):
        normalize_effort(bad)


def test_clamp_output_tokens_caps_at_ceiling() -> None:
    assert MAX_OUTPUT_TOKENS == 128_000
    assert clamp_output_tokens(64_000) == 64_000
    assert clamp_output_tokens(999_999) == 128_000
    assert clamp_output_tokens(0) == 1
    assert clamp_output_tokens(None) == 128_000


# ── Settings validation (the API's 400 rules) ────────────────────────────


def test_validate_accepts_a_valid_opus_5_6_config() -> None:
    validate_opus_5_6_settings(
        model=MODEL_ID,
        effort="high",
        max_thinking_tokens=0,
        max_completion_tokens=32_768,
        thinking={"type": "adaptive"},
        tool_choice="auto",
    )
    # Omitted thinking / unset budget is also fine (adaptive is on).
    validate_opus_5_6_settings(model=MODEL_ID, effort="medium")
    validate_opus_5_6_settings(model="opus-5.6", tool_choice={"type": "none"})


def test_validate_is_noop_for_other_models() -> None:
    # The base config's manual thinking budget is fine for Sonnet 4.6.
    validate_opus_5_6_settings(
        model="claude-sonnet-4-6",
        effort="medium",
        max_thinking_tokens=16_384,
        max_completion_tokens=16_384,
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_thinking_tokens": 16_384},  # manual budget -> 400
        {"max_thinking_tokens": 1},
        {"max_completion_tokens": 128_001},  # over the output ceiling
        {"max_completion_tokens": 0},
        {"thinking": {"type": "disabled"}},
        {"thinking": {"type": "enabled", "budget_tokens": 10_000}},
        {"thinking": {"type": "between_tools"}},
        {"thinking": "disabled"},
        {"tool_choice": "any"},  # forced tool use -> 400
        {"tool_choice": {"type": "required"}},
        {"effort": "off"},
        {"effort": "ultra"},
    ],
)
def test_validate_rejects_settings_the_api_would_400(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        validate_opus_5_6_settings(model=MODEL_ID, **kwargs)


# ── Facts / pricing ──────────────────────────────────────────────────────


def test_capabilities_report_published_facts() -> None:
    caps = capabilities()
    assert caps["model_id"] == "claude-opus-5-6"
    assert caps["context_window_tokens"] == CONTEXT_WINDOW_TOKENS == 1_000_000
    assert caps["max_output_tokens"] == 128_000
    assert caps["input_price_per_mtok_usd"] == 4.0
    assert caps["output_price_per_mtok_usd"] == 20.0
    assert caps["thinking"] == "adaptive (always on)"
    assert caps["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert caps["default_effort"] == "medium"
    assert caps["data_retention_days"] == 30


def test_estimate_cost_uses_list_prices() -> None:
    # 1M input + 1M output = $4 + $20; cache reads are $0.20/MTok.
    assert estimate_cost_usd(1_000_000, 1_000_000) == pytest.approx(24.0)
    assert estimate_cost_usd(0, 0, cache_read_tokens=1_000_000) == pytest.approx(0.20)
    assert estimate_cost_usd(-5, -5) == 0.0


# ── Presets ──────────────────────────────────────────────────────────────


def test_optimizer_preset() -> None:
    preset = optimizer_preset()
    assert preset["model"] == MODEL_ID
    assert preset["backend"] == "claude_chat"
    assert preset["reasoning_effort"] == "high"
    assert preset["rewrite_max_completion_tokens"] <= MAX_OUTPUT_TOKENS


def test_target_preset_never_sets_a_manual_thinking_budget() -> None:
    preset = target_preset()
    assert preset["model"] == MODEL_ID
    assert preset["backend"] == "claude_code_exec"
    assert preset["claude_code_exec_effort"] == "medium"
    assert preset["claude_code_exec_max_thinking_tokens"] == 0
    assert preset["max_completion_tokens"] <= MAX_OUTPUT_TOKENS
    validate_opus_5_6_settings(
        model=preset["model"],
        effort=preset["claude_code_exec_effort"],
        max_thinking_tokens=preset["claude_code_exec_max_thinking_tokens"],
        max_completion_tokens=preset["max_completion_tokens"],
    )


def test_model_preset_is_valid_and_covers_both_roles() -> None:
    preset = model_preset()
    assert preset["optimizer"] == preset["target"] == MODEL_ID
    assert preset["optimizer_backend"] == "claude_chat"
    assert preset["target_backend"] == "claude_code_exec"
    assert preset["claude_code_exec_max_thinking_tokens"] == 0
    assert preset["rewrite_max_completion_tokens"] <= MAX_OUTPUT_TOKENS
    validate_opus_5_6_settings(
        model=preset["optimizer"],
        effort=preset["reasoning_effort"],
        max_completion_tokens=preset["rewrite_max_completion_tokens"],
    )
    validate_opus_5_6_settings(
        model=preset["target"],
        effort=preset["claude_code_exec_effort"],
        max_thinking_tokens=preset["claude_code_exec_max_thinking_tokens"],
    )


def test_high_end_preset_is_the_hardest_legal_configuration() -> None:
    preset = high_end_preset()
    assert preset["model"] == MODEL_ID
    assert preset["effort"] == HIGH_END_EFFORT == "xhigh"
    assert preset["max_output_tokens"] == HIGH_END_MAX_OUTPUT_TOKENS == 128_000
    assert preset["max_turns"] == HIGH_END_MAX_TURNS == 25
    assert preset["thinking"] == {"type": "adaptive"}
    assert preset["max_thinking_tokens"] == 0
    assert preset["tool_choice"] == "auto"
    # The preset must pass the same 400-rule validation as every other
    # Opus 5.6 configuration.
    validate_opus_5_6_settings(
        model=preset["model"],
        effort=preset["effort"],
        max_thinking_tokens=preset["max_thinking_tokens"],
        max_completion_tokens=preset["max_output_tokens"],
        thinking=preset["thinking"],
        tool_choice=preset["tool_choice"],
    )


def test_yaml_preset_matches_model_preset() -> None:
    path = _ROOT / "configs" / "claude-opus-5-6" / "default.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["model"] == model_preset()


# ── Config loading end-to-end ────────────────────────────────────────────


def test_opus_5_6_default_config_loads_and_flattens() -> None:
    flat = flatten_config(
        load_config(str(_ROOT / "configs" / "claude-opus-5-6" / "default.yaml"))
    )
    assert flat["optimizer_model"] == MODEL_ID
    assert flat["target_model"] == MODEL_ID
    assert flat["optimizer_backend"] == "claude_chat"
    assert flat["target_backend"] == "claude_code_exec"
    assert flat["reasoning_effort"] == "high"
    assert flat["claude_code_exec_effort"] == "medium"
    assert flat["claude_code_exec_max_thinking_tokens"] == 0
    # The base config still supplies the non-model defaults.
    assert flat["num_epochs"] == 4


def test_opus_5_6_searchqa_config_loads() -> None:
    flat = flatten_config(
        load_config(str(_ROOT / "configs" / "claude-opus-5-6" / "searchqa.yaml"))
    )
    assert flat["env"] == "searchqa"
    assert flat["optimizer_model"] == MODEL_ID
    assert flat["target_model"] == MODEL_ID
    assert flat["target_backend"] == "claude_code_exec"
    assert flat["claude_code_exec_max_thinking_tokens"] == 0
    assert flat["max_completion_tokens"] == 32_768
    assert flat["skill_init"].endswith("configs/claude-opus-5-6/seed_skill.md")
    assert (_ROOT / flat["skill_init"]).is_file()


def test_seed_skill_is_present_and_opus_specific() -> None:
    text = (_ROOT / "configs" / "claude-opus-5-6" / "seed_skill.md").read_text(
        encoding="utf-8"
    )
    assert len(text) > 1_500
    assert "claude-opus-5-6" in text
    assert "1M" in text or "1,000,000" in text or "1M-token" in text


# ── Backend / harness wiring ─────────────────────────────────────────────


def test_harness_preserves_xhigh_instead_of_downgrading_to_max() -> None:
    assert codex_harness._claude_effort("xhigh") == "xhigh"
    assert codex_harness._claude_effort("max") == "max"
    assert codex_harness._claude_effort("high") == "high"
    assert codex_harness._claude_effort("off") == ""
    assert codex_harness._claude_effort("none") == ""
    assert codex_harness._claude_effort("") == "medium"  # unset -> default
    assert codex_harness._claude_effort("bogus") == "medium"


def test_harness_suppresses_thinking_budget_only_for_opus_5_6() -> None:
    # Opus 5.6: a configured manual budget must never reach the CLI/SDK.
    assert codex_harness._max_thinking_tokens_for_model(MODEL_ID, 16_384) == 0
    assert codex_harness._max_thinking_tokens_for_model("opus-5.6", 16_384) == 0
    # Other models keep the configured budget.
    assert (
        codex_harness._max_thinking_tokens_for_model("claude-sonnet-4-6", 16_384)
        == 16_384
    )
    assert codex_harness._max_thinking_tokens_for_model(MODEL_ID, 0) == 0
    assert codex_harness._max_thinking_tokens_for_model(MODEL_ID, None) == 0


def test_claude_backend_effort_is_lenient_for_other_models() -> None:
    assert claude_backend._effort_for_model("claude-sonnet-4-6", "high") == "high"
    assert claude_backend._effort_for_model("claude-sonnet-4-6", "off") is None
    assert claude_backend._effort_for_model("claude-sonnet-4-6", "bogus") is None
    assert claude_backend._effort_for_model("claude-sonnet-4-6", None) is None


def test_claude_backend_effort_is_strict_for_opus_5_6() -> None:
    assert claude_backend._effort_for_model(MODEL_ID, "xhigh") == "xhigh"
    assert claude_backend._effort_for_model(MODEL_ID, None) is None  # CLI default
    with pytest.raises(ValueError, match="Opus 5.6"):
        claude_backend._effort_for_model(MODEL_ID, "off")
    with pytest.raises(ValueError, match="Opus 5.6"):
        claude_backend._effort_for_model(MODEL_ID, "bogus")
