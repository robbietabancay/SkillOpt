"""Vesper — the Claude Opus 5.6 agent for SkillOpt.

This is an *agent*, not a backend. Backends (``skillopt.model``) are
transports: they move one prompt through one CLI/API and return text.
An agent owns the conversation policy around that transport — which
skill it carries, how deep it thinks, how history is preserved, and
how responses are parsed.

**Vesper** is built for Claude Opus 5.6 (``claude-opus-5-6``,
released 2026-12-21) and encodes the rules that model actually
enforces, instead of leaving them to callers to remember:

* **Effort, never budgets.** Adaptive thinking is always on. The
  agent has no ``max_thinking_tokens`` / sampling knobs at all —
  depth is set with ``effort`` (``low``/``medium``/``high``/``xhigh``/
  ``max``) and validated at construction.
* **Frozen system prompt.** The system prompt (operating rules +
  skill) is built once and cannot change mid-conversation, because
  Opus 5.6 binds a conversation to the system prompt it first saw.
  ``set_skill()`` is only allowed before the first turn.
* **Immutable history.** Every turn re-sends the full history
  verbatim (deep-copied). Earlier turns are never edited, reordered,
  or truncated — editing them returns a 400 on this model.
* **Read by block type, never by position.** Structured responses
  are extracted from the text payload (code fences and leading
  thinking text tolerated), never by assuming the first block is
  text.
* **Output ceiling.** ``max_output_tokens`` is validated against
  Opus 5.6's 128K ceiling.

The transport is injectable, so the agent is fully testable without
a live ``claude`` CLI. The default transport is the Claude Code chat
backend (``skillopt.model.claude_code_backend``), which passes
``effort`` per call and exposes the model's full context window.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from skillopt.model.opus_5_6 import (
    HIGH_END_EFFORT,
    HIGH_END_MAX_OUTPUT_TOKENS,
    HIGH_END_MAX_TURNS,
    MODEL_ID,
    OPTIMIZER_EFFORT,
    TARGET_EFFORT,
    estimate_cost_usd,
    is_opus_5_6,
    normalize_effort,
    resolve_claude_model_id,
    validate_opus_5_6_settings,
)

# The agent's public name. Code may still use the descriptive aliases
# below (``Opus56Agent`` and friends); the product name is Vesper.
AGENT_NAME = "Vesper"
AGENT_SLUG = "vesper"

__all__ = [
    "AGENT_NAME",
    "AGENT_SLUG",
    "AgentResult",
    "Vesper",
    "VesperError",
    "VesperParseError",
    "create_vesper",
    "create_vesper_free",
    # Backwards-compatible aliases (pre-naming API).
    "Opus56Agent",
    "Opus56AgentError",
    "Opus56AgentParseError",
    "create_opus_5_6_agent",
    "extract_answer",
    "extract_answer_tag",
    "extract_json",
    "main",
]

#: Transport protocol: called with the full message history and the
#: agent's validated settings; returns ``(text, usage)`` where usage
#: maps ``prompt_tokens`` / ``completion_tokens`` / ``total_tokens``.
Transport = Callable[..., tuple[str, dict[str, int]]]

_BUILTIN_SKILL = """\
# Working with Claude Opus 5.6

- Do the task end-to-end in one pass; only stop when a decision
  genuinely blocks progress and no safe default exists.
- Use the full context given to you. Do not drop earlier turns.
- Verify every change (tests, build, or re-inspection) before
  claiming it works. Never invent file contents or test results.
- Prefer small, reversible edits; avoid drive-by refactors.
- Preserve required output formats exactly, including
  <answer>...</answer> tags when the task asks for them.
"""

# Operating rules every Opus 5.6 conversation gets, on top of the skill.
_OPERATING_RULES = """\
You are running as Claude Opus 5.6 in a long-running agent session.

- Adaptive thinking is always on; its depth is set by the effort
  level, not by anything you output. Think as deeply as the task
  needs, then answer directly.
- Read response content by block type, never by position. Thinking
  blocks may come first; the final answer is the text content.
- Work in verifiable checkpoints: implement one coherent change,
  verify it, then continue. Do not claim success without evidence
  (a command result, a test, or a re-inspected artifact).
- Never invent file contents, command output, or test results.
- Keep the original task's constraints (paths, formats, tags,
  numeric limits) in view for the whole session, including the
  final answer.
"""


class VesperError(Exception):
    """Base error for Vesper misuse or transport failures."""


class VesperParseError(VesperError):
    """A structured response could not be parsed as JSON."""


def extract_answer_tag(text: str) -> str | None:
    """Return the contents of the first ``<answer>...</answer>`` block.

    Case-insensitive and tolerant of attributes (``<answer id="1">``) and
    surrounding thinking/prose, so a model that answers in free text
    with one tagged result still yields the concise answer.
    """
    match = re.search(
        r"<answer(?:\s[^>]*)?>\s*(.*?)\s*</answer\s*>", text or "", re.DOTALL | re.IGNORECASE
    )
    return match.group(1).strip() if match else None


def extract_json(text: str) -> Any:
    """Extract a JSON value from a model response.

    Tolerates Markdown code fences, leading thinking text, and trailing
    prose. Every fenced block is tried before falling back to a
    ``JSONDecoder.raw_decode`` scan for the first parseable object or
    array, so a second fence or a summary before the payload no longer
    defeats parsing. Raises :class:`VesperParseError` when no JSON value
    can be found.
    """
    payload = (text or "").strip()
    if not payload:
        raise VesperParseError("Model returned an empty response.")
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        pass
    for fence in re.finditer(r"```(?:json)?\s*\n(.*?)```", payload, re.DOTALL | re.IGNORECASE):
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            continue
    decoder = json.JSONDecoder()
    for index, char in enumerate(payload):
        if char not in "{[":
            continue
        try:
            value, _end = decoder.raw_decode(payload[index:])
        except json.JSONDecodeError:
            continue
        return value
    raise VesperParseError(
        "Model response did not contain parseable JSON. "
        f"First 200 chars: {payload[:200]!r}"
    )


def extract_answer(text: str, *, structured: bool = False) -> str | None:
    """Best-effort final answer from a raw model response.

    Structured responses use the ``answer`` / ``final_answer`` field of
    the first parseable JSON value; otherwise an ``<answer>`` tag wins;
    otherwise the caller should keep the raw text.
    """
    if structured:
        try:
            parsed = extract_json(text)
        except VesperParseError:
            return extract_answer_tag(text)
        if isinstance(parsed, dict):
            raw = parsed.get("answer", parsed.get("final_answer"))
            if raw is not None:
                return str(raw)
        return None
    return extract_answer_tag(text)


@dataclass
class AgentResult:
    """One Opus 5.6 turn."""

    text: str
    """Raw text returned by the model."""
    answer: str | None = None
    """Extracted answer: ``<answer>`` contents, or the ``answer`` /
    ``final_answer`` field of a structured JSON response."""
    usage: dict[str, int] = field(default_factory=dict)
    model: str = MODEL_ID
    effort: str = TARGET_EFFORT
    turn: int = 1
    history: list[dict[str, str]] = field(default_factory=list)
    """Deep copy of the conversation history after this turn."""
    free: bool = False
    """True when produced by the zero-cost local engine (cost is $0.00)."""
    stage: str = "target"
    """The role/stage this turn ran as (``target``, ``coding``, …)."""
    elapsed_ms: float = 0.0
    """Wall-clock time spent in the transport for this turn, in ms."""
    verified: bool = False
    """True when the turn asked the model to self-verify before answering."""
    session_usage: dict[str, int] = field(default_factory=dict)
    """Cumulative token usage for the whole conversation after this turn."""
    session_cost_usd: float = 0.0
    """Cumulative estimated cost for the whole conversation after this turn."""

    @property
    def prompt_tokens(self) -> int:
        return int(self.usage.get("prompt_tokens", 0) or 0)

    @property
    def completion_tokens(self) -> int:
        return int(self.usage.get("completion_tokens", 0) or 0)

    @property
    def total_prompt_tokens(self) -> int:
        return int(self.session_usage.get("prompt_tokens", 0) or 0)

    @property
    def total_completion_tokens(self) -> int:
        return int(self.session_usage.get("completion_tokens", 0) or 0)

    @property
    def estimated_cost_usd(self) -> float:
        if self.free:
            return 0.0
        return estimate_cost_usd(self.prompt_tokens, self.completion_tokens)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "answer": self.answer,
            "usage": dict(self.usage),
            "estimated_cost_usd": self.estimated_cost_usd,
            "model": self.model,
            "effort": self.effort,
            "turn": self.turn,
            "free": self.free,
            "stage": self.stage,
            "elapsed_ms": self.elapsed_ms,
            "verified": self.verified,
            "session_usage": dict(self.session_usage),
            "session_cost_usd": self.session_cost_usd,
            "history": copy.deepcopy(self.history),
        }


def _default_transport() -> Transport:
    """The production transport: Claude Code chat with per-call effort."""
    from skillopt.model.claude_code_backend import chat_messages_with_model

    return chat_messages_with_model


def _find_seed_skill() -> Path | None:
    """Locate the shipped Opus 5.6 seed skill relative to this package."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "configs" / "claude-opus-5-6" / "seed_skill.md"
        if candidate.is_file():
            return candidate
    return None


def _load_skill(skill: str | Path | None) -> str:
    """Resolve a skill given as ``None`` (default), a path, or raw text."""
    if skill is None:
        found = _find_seed_skill()
        if found is not None:
            return found.read_text(encoding="utf-8")
        return _BUILTIN_SKILL
    if isinstance(skill, Path) or (
        isinstance(skill, str)
        and len(skill) < 4096
        and "\n" not in skill
        and Path(skill).is_file()
    ):
        return Path(skill).read_text(encoding="utf-8")
    return str(skill)


class Vesper:
    """A reusable agent that drives Claude Opus 5.6 through SkillOpt.

    Parameters
    ----------
    model:
        Must refer to Claude Opus 5.6 (``opus-5.6``, ``claude-opus-5.6``,
        the Bedrock ID, …). Anything else raises :class:`ValueError` —
        this agent's guardrails are Opus 5.6-specific.
    effort:
        Thinking depth. ``high`` for reflection/coding, ``medium``
        (the Anthropic default) for general target rollouts.
    skill:
        ``None`` loads the shipped seed skill, a path loads that file,
        and any other string is used verbatim as the skill document.
    max_output_tokens:
        Must be within Opus 5.6's 128K output ceiling.
    max_turns:
        Maximum number of model calls in one conversation.
    transport:
        Injectable ``(model, messages, ...) -> (text, usage)`` callable.
        Defaults to the Claude Code chat backend.
    stage:
        Usage-accounting stage passed to the transport.
    timeout / retries:
        Passed through to the transport.
    free_local:
        Zero-cost local mode: use the offline rule engine in
        ``skillopt.agents.free`` instead of a model. No network, no
        API key, no ``claude`` CLI, and exactly $0.00 per turn. The
        reported model ID is ``vesper-free-local`` — free mode never
        pretends to be Opus 5.6.
    """

    def __init__(
        self,
        *,
        model: str = MODEL_ID,
        effort: str = TARGET_EFFORT,
        skill: str | Path | None = None,
        max_output_tokens: int = 32_768,
        max_turns: int = 10,
        transport: Transport | None = None,
        stage: str = "target",
        timeout: int | None = None,
        retries: int = 3,
        free_local: bool = False,
    ) -> None:
        if free_local:
            # Local engine: effort is accepted for interface parity but
            # nothing is billed; the model is always the free one.
            from skillopt.agents.free import FREE_MODEL_ID, free_local_transport

            normalized_effort = normalize_effort(effort)  # raises on off/unknown
            if max_turns < 1:
                raise ValueError(f"max_turns must be >= 1, got {max_turns}.")
            try:
                max_output_tokens_int = int(max_output_tokens)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"max_output_tokens must be an integer, got {max_output_tokens!r}."
                ) from exc
            if not 0 < max_output_tokens_int <= 128_000:
                raise ValueError(
                    "max_output_tokens must be within 1..128000 "
                    f"(Opus 5.6's output ceiling), got {max_output_tokens}."
                )
            self.model = FREE_MODEL_ID
            self.free_local = True
            self.effort = normalized_effort
            self.max_output_tokens = int(max_output_tokens)
            self.max_turns = int(max_turns)
            self.stage = stage
            self.timeout = timeout
            self.retries = retries
            self._transport = transport or free_local_transport
            self._history = []
            self._skill = _load_skill(skill)
            self._system_prompt = self._build_system_prompt(self._skill)
            self._session_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            self._last_elapsed_ms = 0.0
            return
        self.free_local = False
        if not is_opus_5_6(model):
            raise ValueError(
                f"Vesper only drives Claude Opus 5.6, got {model!r}. "
                "Use a Claude backend for other models."
            )
        normalized_effort = normalize_effort(effort)  # raises on off/unknown
        validate_opus_5_6_settings(
            model=model,
            effort=normalized_effort,
            max_thinking_tokens=0,
            max_completion_tokens=max_output_tokens,
        )
        if max_turns < 1:
            raise ValueError(f"max_turns must be >= 1, got {max_turns}.")
        self.model = resolve_claude_model_id(model)
        self.effort = normalized_effort
        self.max_output_tokens = int(max_output_tokens)
        self.max_turns = int(max_turns)
        self.stage = stage
        self.timeout = timeout
        self.retries = retries
        self._transport = transport
        self._history: list[dict[str, str]] = []
        self._skill = _load_skill(skill)
        self._system_prompt = self._build_system_prompt(self._skill)
        self._session_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self._last_elapsed_ms = 0.0

    # ── Construction helpers ─────────────────────────────────────────────

    @classmethod
    def for_optimizer(
        cls, *, skill: str | Path | None = None, effort: str | None = None, **kwargs: Any
    ) -> "Vesper":
        """Reflection / skill-editing agent: Opus 5.6 at ``high`` effort."""
        return cls(effort=effort or OPTIMIZER_EFFORT, skill=skill, stage="optimizer", **kwargs)

    @classmethod
    def for_target(
        cls, *, skill: str | Path | None = None, effort: str | None = None, **kwargs: Any
    ) -> "Vesper":
        """General rollout agent: Opus 5.6 at ``medium`` effort (default)."""
        return cls(effort=effort or TARGET_EFFORT, skill=skill, stage="target", **kwargs)

    @classmethod
    def for_coding(
        cls, *, skill: str | Path | None = None, effort: str | None = None, **kwargs: Any
    ) -> "Vesper":
        """Long-running coding agent: Opus 5.6 at ``high`` effort."""
        return cls(effort=effort or "high", skill=skill, stage="coding", **kwargs)

    @classmethod
    def for_high_end(
        cls, *, skill: str | Path | None = None, effort: str | None = None, **kwargs: Any
    ) -> "Vesper":
        """High-end agent: ``xhigh`` effort, 128K output, and 25 turns.

        This is the hardest legal Opus 5.6 configuration for one command:
        adaptive thinking stays on, there is no manual thinking budget,
        and the output ceiling is the full 128K tokens. Explicit
        ``effort`` / ``max_output_tokens`` / ``max_turns`` kwargs still
        win over the profile defaults.
        """
        kwargs.setdefault("max_output_tokens", HIGH_END_MAX_OUTPUT_TOKENS)
        kwargs.setdefault("max_turns", HIGH_END_MAX_TURNS)
        return cls(
            effort=effort or HIGH_END_EFFORT,
            skill=skill,
            stage="high_end",
            **kwargs,
        )

    @staticmethod
    def _build_system_prompt(skill: str) -> str:
        return (
            "# System\n\n"
            + _OPERATING_RULES.strip()
            + "\n\n## Skill\n\n"
            + skill.strip()
            + "\n"
        )

    def build_user_prompt(self, task: str, *, context: str = "") -> str:
        """Build the first-turn user prompt for *task*."""
        parts: list[str] = []
        if context.strip():
            parts.append(f"## Context\n{context.strip()}")
        parts.append(f"## Task\n{task.strip()}")
        return "\n\n".join(parts)

    # ── State ────────────────────────────────────────────────────────────

    @property
    def system_prompt(self) -> str:
        """The frozen system prompt (immutable once the conversation starts)."""
        return self._system_prompt

    @property
    def skill(self) -> str:
        return self._skill

    @property
    def role(self) -> str:
        """The role this agent was built for (its usage-accounting stage)."""
        return self.stage

    @property
    def remaining_turns(self) -> int:
        return max(0, self.max_turns - self.turns_used)

    @property
    def session_usage(self) -> dict[str, int]:
        """Cumulative token usage for this conversation (a copy)."""
        return dict(self._session_usage)

    @property
    def session_cost_usd(self) -> float:
        if self.free_local:
            return 0.0
        return estimate_cost_usd(
            self._session_usage.get("prompt_tokens", 0),
            self._session_usage.get("completion_tokens", 0),
        )

    @property
    def last_elapsed_ms(self) -> float:
        return self._last_elapsed_ms

    def profile(self) -> dict[str, Any]:
        """A JSON-serialisable snapshot of this agent's configuration and
        live session state, for UIs and run metadata."""
        return {
            "agent": AGENT_NAME,
            "agent_slug": AGENT_SLUG,
            "model": self.model,
            "effort": self.effort,
            "role": self.stage,
            "stage": self.stage,
            "free": self.free_local,
            "max_output_tokens": self.max_output_tokens,
            "max_turns": self.max_turns,
            "turns_used": self.turns_used,
            "remaining_turns": self.remaining_turns,
            "usage": dict(self._session_usage),
            "session_cost_usd": self.session_cost_usd,
            "last_elapsed_ms": self._last_elapsed_ms,
            "system_prompt_chars": len(self._system_prompt),
            "system_prompt_sha256": hashlib.sha256(
                self._system_prompt.encode("utf-8")
            ).hexdigest()[:12],
            "skill_chars": len(self._skill),
        }

    def session_summary(self) -> dict[str, Any]:
        """Local-only summary of the conversation (no model call).

        Useful for a session rail or an export: what was asked first,
        what was last answered, and what it cost so far. History itself
        stays verbatim and is never compacted into the model.
        """
        first_task = ""
        last_answer = ""
        for entry in self._history:
            if entry.get("role") == "user" and not first_task:
                content = entry.get("content", "")
                # First turns are stored as a built prompt; show the task.
                if "## Task\n" in content:
                    content = content.split("## Task\n", 1)[1].strip()
                first_task = content
            if entry.get("role") == "assistant":
                last_answer = extract_answer_tag(entry.get("content", "")) or entry.get(
                    "content", ""
                )
        return {
            "model": self.model,
            "effort": self.effort,
            "role": self.stage,
            "free": self.free_local,
            "turns": self.turns_used,
            "remaining_turns": self.remaining_turns,
            "usage": dict(self._session_usage),
            "session_cost_usd": self.session_cost_usd,
            "first_task": first_task,
            "last_answer": last_answer,
        }

    def export_history(self) -> dict[str, Any]:
        """JSON-serialisable export of profile + full verbatim history."""
        return {
            "profile": self.profile(),
            "summary": self.session_summary(),
            "history": self.history,
        }

    @property
    def history(self) -> list[dict[str, str]]:
        """A deep copy of the conversation history; safe to mutate."""
        return copy.deepcopy(self._history)

    def set_skill(self, skill: str | Path | None) -> None:
        """Replace the skill before the first turn.

        Raises once any turn has run: Opus 5.6 binds a conversation to
        the system prompt it started with, so a mid-conversation skill
        change would be a protocol error, not a feature. Start a new
        agent (or :meth:`reset`) to change the skill.
        """
        if self._history:
            raise VesperError(
                "Cannot change the skill after the first turn: Opus 5.6 "
                "binds a conversation to its initial system prompt. "
                "Create a new Vesper (or call reset()) instead."
            )
        self._skill = _load_skill(skill)
        self._system_prompt = self._build_system_prompt(self._skill)

    def reset(self) -> None:
        """Clear history and session accounting. The frozen system
        prompt and skill are kept."""
        self._history.clear()
        self._session_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self._last_elapsed_ms = 0.0

    # ── Running ───────────────────────────────────────────────────────────

    def run(
        self,
        task: str,
        *,
        context: str = "",
        structured: bool = False,
        verify: bool = False,
    ) -> AgentResult:
        """Start a conversation with *task* and return the first turn.

        With ``verify=True`` the model is asked to self-check its work
        against the task and cite concrete evidence before answering.
        """
        if self._history:
            raise VesperError(
                "run() starts a new conversation. Use follow_up() to "
                "continue this one, or reset() to start over."
            )
        if not str(task).strip():
            raise VesperError("Refusing to send an empty task to the model.")
        return self._call(
            self.build_user_prompt(task, context=context),
            structured=structured,
            verify=verify,
        )

    def follow_up(
        self, message: str, *, structured: bool = False, verify: bool = False
    ) -> AgentResult:
        """Continue the conversation with a new user message."""
        if not self._history:
            raise VesperError("follow_up() requires run() first.")
        return self._call(message.strip(), structured=structured, verify=verify)

    def answer(self, task: str, *, context: str = "") -> str:
        """Convenience: run *task* and return the final text."""
        return self.run(task, context=context).text

    def _call(
        self, user_text: str, *, structured: bool = False, verify: bool = False
    ) -> AgentResult:
        if self.turns_used >= self.max_turns:
            raise VesperError(
                f"Agent reached its turn limit ({self.max_turns} turns). "
                "Call reset() to start a new conversation."
            )
        if not user_text.strip():
            raise VesperError("Refusing to send an empty message to the model.")
        transport = self._transport or _default_transport()
        # Send the whole history verbatim, deep-copied: never mutate or
        # truncate earlier turns. The system prompt is the frozen one.
        messages = [{"role": "system", "content": self._system_prompt}]
        messages.extend(copy.deepcopy(self._history))
        messages.append({"role": "user", "content": user_text})
        if structured or verify:
            suffix = ""
            if structured:
                suffix += (
                    "\n\nRespond with a single JSON object only (no prose, "
                    "no code fences). Include an \"answer\" field."
                )
            if verify:
                suffix += (
                    "\n\nVerification required: before answering, check your "
                    "work against the task and cite concrete evidence "
                    "(a calculation, a test result, or re-inspected output). "
                    "If anything is uncertain, say so instead of guessing."
                )
            messages[-1] = {"role": "user", "content": user_text + suffix}
        started = time.perf_counter()
        try:
            text, usage = transport(
                model=self.model,
                messages=messages,
                max_completion_tokens=self.max_output_tokens,
                retries=self.retries,
                stage=self.stage,
                timeout=self.timeout,
                reasoning_effort=self.effort,
            )
        except VesperError:
            raise
        except Exception as exc:  # noqa: BLE001 - surface transport failures as agent errors
            raise VesperError(
                f"Opus 5.6 transport failed for model {self.model!r}: {exc}"
            ) from exc
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        text = str(text or "")
        if not text.strip():
            raise VesperError("Opus 5.6 transport returned an empty response.")
        # Parse before recording: a malformed structured response is not a
        # completed turn, so the caller can retry the same message.
        answer = extract_answer(text, structured=structured)
        if structured and answer is None:
            # extract_answer returns None for non-dict JSON too; require an
            # explicit answer field for structured turns.
            raise VesperParseError(
                "Structured response did not include an \"answer\" field."
            )
        self._history.append({"role": "user", "content": user_text})
        self._history.append({"role": "assistant", "content": text})
        usage = dict(usage or {})
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            self._session_usage[key] += int(usage.get(key, 0) or 0)
        self._last_elapsed_ms = elapsed_ms
        return AgentResult(
            text=text,
            answer=answer,
            usage=usage,
            model=self.model,
            effort=self.effort,
            turn=self.turns_used,
            history=self.history,
            free=self.free_local,
            stage=self.stage,
            elapsed_ms=elapsed_ms,
            verified=verify,
            session_usage=dict(self._session_usage),
            session_cost_usd=self.session_cost_usd,
        )

    @property
    def turns_used(self) -> int:
        return len(self._history) // 2


def create_vesper(role: str = "target", **kwargs: Any) -> Vesper:
    """Factory: ``role`` is one of ``optimizer``, ``target``, ``coding``,
    or ``high_end`` (``xhigh`` effort, 128K output, 25 turns)."""
    factories = {
        "optimizer": Vesper.for_optimizer,
        "target": Vesper.for_target,
        "coding": Vesper.for_coding,
        "high_end": Vesper.for_high_end,
    }
    try:
        factory = factories[str(role).strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unknown Opus 5.6 agent role {role!r}. Expected one of: "
            f"{', '.join(sorted(factories))}."
        ) from None
    return factory(**kwargs)


def create_vesper_free(role: str = "target", **kwargs: Any) -> Vesper:
    """Factory for zero-cost free mode: ``role`` is ``optimizer``,
    ``target``, ``coding``, or ``high_end``. Answers come from the local
    rule engine in :mod:`skillopt.agents.free`; every turn costs
    exactly $0.00.
    """
    factories = {
        "optimizer": Vesper.for_optimizer,
        "target": Vesper.for_target,
        "coding": Vesper.for_coding,
        "high_end": Vesper.for_high_end,
    }
    try:
        factory = factories[str(role).strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unknown Vesper free-mode role {role!r}. Expected one of: "
            f"{', '.join(sorted(factories))}."
        ) from None
    return factory(free_local=True, **kwargs)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="skillopt.agents",
        description="Run a task with the Claude Opus 5.6 agent.",
    )
    parser.add_argument("--task", required=True, help="Task for the agent.")
    parser.add_argument("--context", default="", help="Background context to prepend.")
    parser.add_argument("--skill", default=None, help="Skill file or inline skill text.")
    parser.add_argument(
        "--role",
        default="target",
        choices=["optimizer", "target", "coding", "high_end"],
        help="optimizer | target | coding | high_end (xhigh, 128K output, 25 turns)",
    )
    parser.add_argument(
        "--high-end",
        action="store_true",
        help="Use the high-end profile: xhigh effort, 128K output, 25 turns.",
    )
    parser.add_argument("--effort", default=None, help="low | medium | high | xhigh | max")
    parser.add_argument(
        "--max-output-tokens",
        type=int,
        default=None,
        help="Output-token budget (role default when omitted).",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help="Turn limit (role default when omitted).",
    )
    parser.add_argument("--structured", action="store_true", help="Require a JSON object response.")
    parser.add_argument("--verify", action="store_true", help="Ask the model to self-verify with evidence before answering.")
    parser.add_argument("--dry-run", action="store_true", help="Print the built prompts and exit.")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.high_end:
        args.role = "high_end"
    kwargs: dict[str, Any] = {"skill": args.skill}
    if args.max_output_tokens is not None:
        kwargs["max_output_tokens"] = args.max_output_tokens
    if args.max_turns is not None:
        kwargs["max_turns"] = args.max_turns
    if args.effort is not None:
        kwargs["effort"] = args.effort
    agent = create_vesper(args.role, **kwargs)
    if args.dry_run:
        # No model call: show exactly what would be sent.
        print(
            f"model={agent.model} effort={agent.effort} "
            f"max_output_tokens={agent.max_output_tokens} "
            f"max_turns={agent.max_turns} stage={agent.stage}"
        )
        print("=== SYSTEM PROMPT ===")
        print(agent.system_prompt)
        print("=== USER PROMPT ===")
        print(agent.build_user_prompt(args.task, context=args.context))
        return 0
    result = agent.run(args.task, context=args.context, structured=args.structured, verify=args.verify)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(result.text)
    return 0


# Backwards-compatible aliases for the pre-naming API.
Opus56Agent = Vesper
Opus56AgentError = VesperError
Opus56AgentParseError = VesperParseError
create_opus_5_6_agent = create_vesper


if __name__ == "__main__":
    raise SystemExit(main())
