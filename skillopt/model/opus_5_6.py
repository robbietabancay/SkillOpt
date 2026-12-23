"""Claude Opus 5.6 (``claude-opus-5-6``) model knowledge for SkillOpt.

This module is the single source of truth for the facts SkillOpt needs in
order to drive Claude Opus 5.6 safely. It is deliberately dependency-free:
it imports nothing from the rest of ``skillopt`` so backends, the harness,
and tests can use it without import cycles.

Facts are taken from Anthropic's Claude Platform documentation
(``platform.claude.com/docs/en/models/opus-5-6/``), checked 2026-12-23:

* Released 2026-12-21; fixed model ID ``claude-opus-5-6`` (no date suffix,
  no separate alias).
* 1M-token context window, 128K-token maximum output.
* ``$4`` / ``$20`` per MTok (input / output); cache reads ``$0.20`` / MTok.
* Adaptive thinking is *always on* — it cannot be disabled and manual
  ``thinking`` budgets are rejected with a 400. Depth is controlled with
  ``effort`` (``low`` / ``medium`` / ``high`` / ``xhigh`` / ``max``;
  default ``medium``).
* Requires 30-day data retention unless the organisation is eligible for
  zero-data-retention (ZDR); on the Claude API a non-compliant request
  returns a 400.
* ``tool_choice`` must be ``auto`` or ``none`` — forced tool use is
  rejected. Earlier turns must be echoed back unchanged when thinking
  blocks are sent back.

Why this module exists: the rest of SkillOpt was built around Sonnet 4.6,
whose defaults (a 16,384-token manual thinking budget, ``xhigh`` mapped
down to ``max``) are exactly the settings Opus 5.6 rejects. Rather than
scattering ``if model == "claude-opus-5-6"`` checks, backends call the
helpers here and the presets in :func:`model_preset` produce configs that
are valid by construction.
"""

from __future__ import annotations

from typing import Any

# ── Identity ──────────────────────────────────────────────────────────────

MODEL_ID = "claude-opus-5-6"
"""Canonical Claude API / Claude Code model ID (fixed, no date suffix)."""

BEDROCK_MODEL_ID = "global.anthropic.claude-opus-5-6"
"""Bedrock (``bedrock-runtime``) model ID. Use this on Bedrock only."""

RELEASED = "2026-12-21"
KNOWLEDGE_CUTOFF = "2026-10"
RETIREMENT_NOT_SOONER_THAN = "2027-12-21"

# ── Limits and pricing (USD per million tokens) ──────────────────────────

CONTEXT_WINDOW_TOKENS = 1_000_000
MAX_OUTPUT_TOKENS = 128_000
INPUT_PRICE_PER_MTOK_USD = 4.0
OUTPUT_PRICE_PER_MTOK_USD = 20.0
CACHE_READ_PRICE_PER_MTOK_USD = 0.20
CACHE_WRITE_5M_PRICE_PER_MTOK_USD = 5.0
CACHE_WRITE_1H_PRICE_PER_MTOK_USD = 8.0
BATCH_DISCOUNT = 0.5

# ── Thinking / effort ─────────────────────────────────────────────────────

#: Adaptive thinking is always on for Opus 5.6; ``effort`` is the only control.
ADAPTIVE_THINKING_ALWAYS_ON = True
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"

# ── Data retention ────────────────────────────────────────────────────────

DATA_RETENTION_DAYS = 30
DATA_RETENTION_NOTE = (
    "Claude Opus 5.6 requires 30-day data retention unless your "
    "organisation is eligible for zero data retention (ZDR). Non-compliant "
    "requests on the Claude API return a 400 error. If your workspace is "
    "ZDR-only, enable 30-day retention for a separate workspace or stay "
    "on a model that does not require retention."
)

# ── Effort recommendations for SkillOpt's two roles ──────────────────────
#
# The optimizer (reflection / skill editing) reasons over whole minibatch
# trajectories, so it gets ``high``. The target runs long-horizon agent
# rollouts in Claude Code, where Anthropic's default ``medium`` is the
# right starting point and ``high`` is the escalation for tasks that need
# more sustained thinking. Both use the model itself for thinking depth;
# neither sets a manual thinking budget.

OPTIMIZER_EFFORT = "high"
TARGET_EFFORT = "medium"
OPTIMIZER_REWRITE_MAX_COMPLETION_TOKENS = 64_000
TARGET_MAX_COMPLETION_TOKENS = 32_768

# The high-end profile is the "hardest legal" Opus 5.6 configuration: the
# second-highest effort level, the full 128K output ceiling, and room for
# long multi-turn work. It is still valid by construction — adaptive
# thinking stays on, no manual budget is set, and tool use stays ``auto``.
HIGH_END_EFFORT = "xhigh"
HIGH_END_MAX_OUTPUT_TOKENS = MAX_OUTPUT_TOKENS
HIGH_END_MAX_TURNS = 25


def _normalize_id_key(model: Any) -> str:
    """Reduce a model reference to a comparable key.

    Handles the spellings users actually type: ``opus-5.6``,
    ``opus_5_6``, ``claude-opus-5.6``, ``anthropic/claude-opus-5-6`` and
    the Bedrock ``global.anthropic.claude-opus-5-6`` form.
    """
    key = str(model or "").strip().lower()
    if key.startswith("global.anthropic."):
        key = key[len("global.anthropic."):]
    elif key.startswith("anthropic/"):
        key = key[len("anthropic/"):]
    return key.replace("_", "-").replace(".", "-")


def is_opus_5_6(model: Any) -> bool:
    """Return True if *model* refers to Claude Opus 5.6, in any spelling."""
    return _normalize_id_key(model) in {"claude-opus-5-6", "opus-5-6"}


def resolve_claude_model_id(model: str) -> str:
    """Resolve a friendly Opus 5.6 name to the ID SkillOpt should pass on.

    ``opus-5.6``, ``claude-opus-5.6`` and ``anthropic/claude-opus-5-6``
    all become the canonical ``claude-opus-5-6``. A Bedrock reference
    (``global.anthropic.claude-opus-5-6``) is preserved, because Bedrock
    routing needs that prefix. Any other model is returned unchanged, so
    callers can pass every model through this function unconditionally.
    """
    if not model:
        return model
    if not is_opus_5_6(model):
        return model
    if str(model).strip().lower().startswith("global.anthropic."):
        return BEDROCK_MODEL_ID
    return MODEL_ID


def normalize_effort(effort: Any, *, default: str = DEFAULT_EFFORT) -> str:
    """Validate an Opus 5.6 effort level, returning the canonical spelling.

    Unlike the lenient normalisers used for older Claude models, this
    raises on unknown values and on attempts to turn thinking off: Opus
    5.6 rejects ``thinking: {"type": "disabled"}``, so ``off`` / ``none``
    / ``disabled`` must become ``low`` instead of silently dropping.
    """
    if effort is None or str(effort).strip() == "":
        return default
    normalized = str(effort).strip().lower()
    if normalized in VALID_EFFORTS:
        return normalized
    if normalized in {"off", "none", "disabled"}:
        raise ValueError(
            "Claude Opus 5.6 cannot disable thinking (adaptive thinking is "
            "always on). Use effort 'low' for the least thinking instead "
            f"of {effort!r}."
        )
    raise ValueError(
        f"Invalid effort {effort!r} for Claude Opus 5.6. "
        f"Valid efforts: {', '.join(VALID_EFFORTS)} (default {default!r})."
    )


def clamp_output_tokens(value: Any, *, ceiling: int = MAX_OUTPUT_TOKENS) -> int:
    """Clamp a requested output-token budget to Opus 5.6's 128K ceiling."""
    try:
        tokens = int(value)
    except (TypeError, ValueError):
        return ceiling
    return max(1, min(tokens, ceiling))


def _thinking_type(thinking: Any) -> str | None:
    if thinking is None:
        return None
    if isinstance(thinking, dict):
        return str(thinking.get("type", "")).strip().lower() or None
    return str(thinking).strip().lower() or None


def _tool_choice_type(tool_choice: Any) -> str | None:
    if tool_choice is None:
        return None
    if isinstance(tool_choice, dict):
        return str(tool_choice.get("type", "")).strip().lower() or None
    return str(tool_choice).strip().lower() or None


def validate_opus_5_6_settings(
    *,
    model: Any = None,
    effort: Any = None,
    max_thinking_tokens: Any = None,
    max_completion_tokens: Any = None,
    thinking: Any = None,
    tool_choice: Any = None,
) -> None:
    """Reject settings that Anthropic's API returns a 400 for on Opus 5.6.

    No-op for non-Opus models, so callers may invoke it unconditionally.
    The checks mirror the migration guide's request requirements:

    * thinking must be omitted or ``{"type": "adaptive"}`` — ``disabled``,
      ``enabled`` (manual budgets) and ``between_tools`` are rejected;
    * manual thinking budgets (``max_thinking_tokens > 0``) are rejected —
      use ``effort`` instead;
    * ``max_completion_tokens`` must be within the 128K output ceiling;
    * ``tool_choice`` must be ``auto`` or ``none`` — forced tool use is
      rejected.
    """
    if model is not None and not is_opus_5_6(model):
        return
    if effort is not None:
        normalize_effort(effort)  # raises with an actionable message
    if max_thinking_tokens is not None:
        try:
            budget = int(max_thinking_tokens)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"max_thinking_tokens for Claude Opus 5.6 must be an "
                f"integer (0 or unset), got {max_thinking_tokens!r}."
            ) from exc
        if budget > 0:
            raise ValueError(
                "Claude Opus 5.6 rejects manual thinking budgets "
                f"(max_thinking_tokens={budget}). Adaptive thinking is "
                "always on: set max_thinking_tokens to 0 and control "
                "thinking depth with effort instead."
            )
    if max_completion_tokens is not None:
        try:
            tokens = int(max_completion_tokens)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"max_completion_tokens for Claude Opus 5.6 must be an "
                f"integer, got {max_completion_tokens!r}."
            ) from exc
        if tokens <= 0:
            raise ValueError(
                f"max_completion_tokens for Claude Opus 5.6 must be "
                f"positive, got {tokens}."
            )
        if tokens > MAX_OUTPUT_TOKENS:
            raise ValueError(
                f"max_completion_tokens={tokens} exceeds Claude Opus "
                f"5.6's {MAX_OUTPUT_TOKENS}-token output ceiling. Clamp "
                "with clamp_output_tokens() or lower the budget."
            )
    thinking_type = _thinking_type(thinking)
    if thinking_type is not None and thinking_type != "adaptive":
        raise ValueError(
            f"Claude Opus 5.6 only accepts thinking type 'adaptive' "
            f"(or an omitted thinking setting); got {thinking_type!r}. "
            "Use effort to control how much it thinks."
        )
    choice_type = _tool_choice_type(tool_choice)
    if choice_type is not None and choice_type not in {"auto", "none"}:
        raise ValueError(
            "Claude Opus 5.6 rejects forced tool use: tool_choice must "
            f"be 'auto' or 'none', got {choice_type!r}. Ask for the tool "
            "in the prompt instead."
        )


def estimate_cost_usd(
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
) -> float:
    """Estimate Opus 5.6 API cost in USD (list prices, batch discount excluded)."""
    return (
        max(0, input_tokens) * INPUT_PRICE_PER_MTOK_USD / 1_000_000
        + max(0, output_tokens) * OUTPUT_PRICE_PER_MTOK_USD / 1_000_000
        + max(0, cache_read_tokens) * CACHE_READ_PRICE_PER_MTOK_USD / 1_000_000
    )


def capabilities() -> dict[str, Any]:
    """Structured facts about Opus 5.6, for docs, run metadata and tests."""
    return {
        "model_id": MODEL_ID,
        "bedrock_model_id": BEDROCK_MODEL_ID,
        "released": RELEASED,
        "knowledge_cutoff": KNOWLEDGE_CUTOFF,
        "context_window_tokens": CONTEXT_WINDOW_TOKENS,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "input_price_per_mtok_usd": INPUT_PRICE_PER_MTOK_USD,
        "output_price_per_mtok_usd": OUTPUT_PRICE_PER_MTOK_USD,
        "cache_read_price_per_mtok_usd": CACHE_READ_PRICE_PER_MTOK_USD,
        "thinking": "adaptive (always on)",
        "efforts": list(VALID_EFFORTS),
        "default_effort": DEFAULT_EFFORT,
        "data_retention_days": DATA_RETENTION_DAYS,
        "data_retention_note": DATA_RETENTION_NOTE,
        "input_modalities": ["text", "images"],
        "output_modalities": ["text"],
    }


# ── Presets ───────────────────────────────────────────────────────────────
#
# A preset is a plain dict. ``model_preset()`` is exactly the ``model:``
# section shipped in ``configs/claude-opus-5-6/default.yaml`` — the test
# suite asserts the YAML and this function agree, so the two cannot drift.


def optimizer_preset() -> dict[str, Any]:
    """Optimizer role: Claude Code CLI chat, Opus 5.6 at ``high`` effort."""
    return {
        "backend": "claude_chat",
        "model": MODEL_ID,
        "reasoning_effort": OPTIMIZER_EFFORT,
        "rewrite_max_completion_tokens": OPTIMIZER_REWRITE_MAX_COMPLETION_TOKENS,
    }


def target_preset() -> dict[str, Any]:
    """Target role: Claude Code exec harness, Opus 5.6 at ``medium`` effort.

    ``claude_code_exec_max_thinking_tokens`` is explicitly 0: the base
    config's 16,384-token manual budget would be rejected by Opus 5.6.
    """
    return {
        "backend": "claude_code_exec",
        "model": MODEL_ID,
        "claude_code_exec_effort": TARGET_EFFORT,
        "claude_code_exec_max_thinking_tokens": 0,
        "max_completion_tokens": TARGET_MAX_COMPLETION_TOKENS,
    }


def high_end_preset() -> dict[str, Any]:
    """High-end agent profile: ``xhigh`` effort and the 128K output ceiling.

    This is the settings bundle for a single hard Vesper command rather
    than a training config. It deliberately keeps the two rules Opus 5.6
    enforces: adaptive thinking (no manual budget) and non-forced tool
    use (``tool_choice="auto"``).
    """
    return {
        "model": MODEL_ID,
        "effort": HIGH_END_EFFORT,
        "max_output_tokens": HIGH_END_MAX_OUTPUT_TOKENS,
        "max_turns": HIGH_END_MAX_TURNS,
        "thinking": {"type": "adaptive"},
        "max_thinking_tokens": 0,
        "tool_choice": "auto",
    }


def model_preset() -> dict[str, Any]:
    """Structured ``model:`` section for a full Opus 5.6 training run.

    The optimizer edits skills through the ``claude_chat`` CLI chat
    backend; the target rolls out through the ``claude_code_exec``
    harness so the reflector sees real tool traces. Both roles use
    Opus 5.6. No manual thinking budget is set anywhere.
    """
    return {
        "backend": "claude_chat",
        "optimizer": MODEL_ID,
        "target": MODEL_ID,
        "optimizer_backend": "claude_chat",
        "target_backend": "claude_code_exec",
        "reasoning_effort": OPTIMIZER_EFFORT,
        "rewrite_reasoning_effort": "",
        "rewrite_max_completion_tokens": OPTIMIZER_REWRITE_MAX_COMPLETION_TOKENS,
        "claude_code_exec_effort": TARGET_EFFORT,
        # Opus 5.6 rejects manual thinking budgets; effort controls depth.
        "claude_code_exec_max_thinking_tokens": 0,
        "claude_trace_to_optimizer": True,
    }
