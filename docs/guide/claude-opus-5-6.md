# Claude Opus 5.6

[Claude Opus 5.6](https://www.anthropic.com/claude/opus)
(`claude-opus-5-6`, released 2026-12-21) is Anthropic's frontier model
for long-running agentic coding and knowledge work. SkillOpt ships
first-class support for it: a model registry, validated presets, and
backend guards for the settings Opus 5.6 rejects.

The Claude backends in SkillOpt are **CLI backends**, not a direct
Anthropic API client: `claude_chat` runs `claude -p` and
`claude_code_exec` runs the Claude Code harness. Install and log in to
the `claude` CLI once, then everything below is configuration.

## Facts that shape the config

| Fact | Value |
|---|---|
| Model ID | `claude-opus-5-6` (fixed; no date suffix) |
| Bedrock (`bedrock-runtime`) | `global.anthropic.claude-opus-5-6` |
| Context window | 1M tokens |
| Max output | 128K tokens |
| Pricing | $4 / $20 per MTok (input / output); cache reads $0.20 |
| Thinking | Adaptive, **always on** — depth is set by `effort` only |
| Effort levels | `low`, `medium` (default), `high`, `xhigh`, `max` |
| Data retention | 30 days required unless your organisation is ZDR-eligible |

## Quick start

```bash
# 1. Install and authenticate the Claude Code CLI, then confirm the
#    model is available on your account (a non-compliant ZDR workspace
#    returns a 400 — enable 30-day retention for a separate workspace).
claude --version

# 2. Run SearchQA training with both roles on Opus 5.6.
#    Materialise the SearchQA split first if data/searchqa_split is
#    not present yet (see Installation).
python scripts/train.py --config configs/claude-opus-5-6/searchqa.yaml
```

The SearchQA example uses the Opus 5.6 **seed skill**
(`configs/claude-opus-5-6/seed_skill.md`) instead of the generic
initial skill. It is a starting point for the reflection loop, not a
hand-tuned result.

For any other environment, copy the `model:` block from
`configs/claude-opus-5-6/default.yaml` into that environment's
config. The preset is also available as code
(`skillopt.model.opus_5_6.model_preset()`), and a test keeps the YAML
and the function in sync.

## Meet Vesper

Training configs are one way to use Opus 5.6. For ad-hoc work, use
the dedicated agent, **Vesper**, in `skillopt.agents` — it owns the
conversation policy (skill, effort, frozen system prompt, immutable
history) instead of leaving those rules to callers:

```python
from skillopt.agents import Vesper, create_vesper

agent = create_vesper("target")  # or "optimizer" / "coding"
result = agent.run("Review this diff and fix the failing test", context="...")
print(result.answer, result.estimated_cost_usd)
agent.follow_up("Now add a regression test for it")
```

Vesper only drives `claude-opus-5-6` (it raises otherwise), validates
effort and the 128K output ceiling at construction, has no manual
thinking-budget knobs, and refuses to change the skill
mid-conversation — Opus 5.6 binds a conversation to its initial
system prompt. The default transport is the Claude Code chat
backend; inject any `transport` callable for testing. There is also
a CLI, which supports `--dry-run` to inspect exactly what would be
sent:

```bash
python -m skillopt.agents --task "What is 6*7?" --dry-run
python -m skillopt.agents --task "Refactor auth.py" --role coding --effort high
```

### High-end commands

For the hardest single tasks, use the **high-end profile**: `xhigh`
effort, the full 128K output ceiling, and 25 turns — still valid by
construction (adaptive thinking on, no manual budget, `tool_choice`
`auto`). It is available as `Vesper.for_high_end()`,
`create_vesper("high_end")`, the `--role high_end` / `--high-end` CLI
flag, and the "High end" role in the web apps:

```bash
python -m skillopt.agents \
  --task "Fix the failing test end-to-end, then verify it." \
  --high-end --structured --json
```

`--dry-run` prints the resolved settings (`model=... effort=xhigh
max_output_tokens=128000 max_turns=25 stage=high_end`) and the exact
prompts, so the command can be inspected before spending a live call.
A scripted-transport test in `tests/test_opus_5_6_agent.py` runs a
structured first turn plus a verbatim-history follow-up at these
settings; a real Claude CLI run still needs `claude` installed and
logged in.

### Vesper 2.0

The current agent and UI add session observability and verification on
top of the original guardrails:

- **Session profile & summary** — `agent.profile()`,
  `agent.session_summary()`, and `agent.export_history()` expose
  configuration, cumulative usage, cost, latency, and remaining turns
  without a model call. The web app serves the same data at
  `GET /api/profile` and `GET /api/history`.
- **Verification mode** — `run(..., verify=True)` / the Verify toggle
  asks the model to self-check and cite concrete evidence before
  answering; history stays clean.
- **Robust parsing** — `extract_json()` tries every code fence and
  scans past prose with a JSON decoder, and `extract_answer_tag()`
  is case/attribute tolerant. A malformed structured response is not
  recorded as a completed turn.
- **Session accounting** — every `AgentResult` carries `elapsed_ms`,
  `session_usage`, and `session_cost_usd`.
- **UI/UX** — command palette (⌘K), quick/deep/high-end presets,
  light/dark theme, stop button with live elapsed timer, per-message
  copy/resend actions, safe Markdown rendering, persisted settings,
  and history export.

### One web app: Vesper App

The `vesper_app` package merges chat, the Prompt Studio, and the
creative studio into one shell with one session store and one
serving mode — prefer it for day-to-day use. The earlier
`vesper_web` / `vesper_prompt` / `vesper_studio` packages still
work as standalone servers.

```bash
python -m vesper_app --host 0.0.0.0 --port 8000 --free
```

Sidebar navigation switches between Chat & Prompt, 3D Studio,
Video Editor, and Prompt to Video; chat and prompt sends share
the same conversation, and mode/session state persists in the
browser.

### Vesper on the web

`vesper_web` is a dependency-free chat UI for Vesper (stdlib HTTP
server, one static page):

```bash
python -m vesper_web --host 0.0.0.0 --port 8000 --free
```

Vesper has three serving modes:

| Mode | Transport | Cost |
|---|---|---|
| `live` | Real Claude Opus 5.6 via the `claude` CLI | Your Claude subscription / API arrangement |
| `free` | Local rule engine (`skillopt.agents.free`) | **$0.00** — no network, no key, no CLI |
| `demo` | Deterministic canned answers | $0.00 (UI exercise only) |

Auto mode (the default) uses `live` only when a `claude` executable
is on PATH, otherwise `free` — so the web UI is useful and cost-free
out of the box. Free mode answers arithmetic, unit conversions, text
tools, common Python code templates, and Opus 5.6 facts, and is
honest about everything else: it never pretends to be Opus 5.6.
Pick a role and effort, send a task, and follow up in the same
session — changing role or effort starts a fresh conversation,
matching Vesper's frozen system prompt.

### Prompting Vesper on the web

`vesper_prompt` (the **Prompt Studio**) is a dedicated web app for
prompting Vesper, on the same three modes:

```bash
python -m vesper_prompt --host 0.0.0.0 --port 8001 --free
```

Compose a task and context, pick a role, effort, output-token budget,
and turn limit, then hit **Preview prompts** to see the exact system
and user prompts Vesper will send (no model call), or **Send to
Vesper** to run it. The right-hand inspector shows the answer, raw
JSON, conversation history, and prompt preview; example prompts and
browser-saved prompts are included. Follow-ups keep the same session
— changing role, effort, or limits starts a fresh conversation.

### Vesper Studio (3D, video, video editor)

`vesper_studio` adds a creative workspace to the same stack — all rendering happens in the browser, so it is local and $0.00:

```bash
python -m vesper_studio --host 0.0.0.0 --port 8002
```

- **3D Studio** — a dependency-free software 3D renderer (cube, pyramid, sphere, cone) with orbit drag, auto-rotate, flat shading, and a light-angle control.
- **Video Editor** — load a local video file, trim in/out, add a text overlay, apply a filter, change speed, and export a WebM through MediaRecorder. Files never leave the device.
- **Prompt to Video** — describe a scene; a local planner turns the prompt into a scene spec (sunset, ocean, city, space…) and a procedural renderer animates it to a downloadable WebM.


## Roles and effort

| Role | Backend | Effort | Why |
|---|---|---|---|
| Optimizer (reflection / skill edits) | `claude_chat` | `high` | Reasons over whole minibatch trajectories; deeper thinking pays off. |
| Target (rollout) | `claude_code_exec` | `medium` | Anthropic's default for long-horizon agentic work; raise to `high` for hard tasks. |

Both roles use `claude-opus-5-6`. `rewrite_max_completion_tokens`
stays at 64,000 — comfortably inside the 128K output ceiling.

## What breaks if you just swap the model ID

Changing only `model: claude-sonnet-4-6` → `claude-opus-5-6` in an old
config fails in practice. The presets and guards handle all of these:

1. **Manual thinking budgets.** The base config sets
   `claude_code_exec_max_thinking_tokens: 16384`. Opus 5.6 rejects
   any manual budget with a 400 ("use `thinking.type.adaptive` and
   `output_config.effort`"). The preset sets it to `0`, and the
   harness suppresses a configured budget whenever the model is
   Opus 5.6.
2. **Disabling thinking.** `thinking: {"type": "disabled"}`,
   `between_tools`, and manual `budget_tokens` are all rejected.
   Thinking is always on; `low` effort is the floor, not off. The
   `claude_chat` backend now raises on `off`/unknown efforts for
   Opus 5.6 instead of silently dropping them.
3. **`xhigh` downgrade.** The Claude Code harness previously mapped
   `xhigh` → `max`. It now preserves `xhigh`, which is a distinct
   level on Opus 5.6.
4. **Forced tool use.** `tool_choice` must be `auto` or `none`.
   Ask for a tool in the prompt; do not force it.
5. **Output over 128K.** Budgets above 128K tokens are invalid.
   `clamp_output_tokens()` / `validate_opus_5_6_settings()` in
   `skillopt/model/opus_5_6.py` enforce the ceiling.
6. **Editing earlier turns.** When thinking blocks are sent back,
   echo earlier turns unchanged — editing them returns a 400
   ("bound to a different conversation"). SkillOpt's CLI backends
   rebuild prompts from structured messages rather than mutating
   history, but do not hand-edit saved traces.
7. **Data retention.** If your workspace is ZDR-only and not
   eligible for Opus 5.6 under ZDR, requests return a 400 (or 403
   on Google Cloud). Enable 30-day retention for a separate
   workspace and run Opus 5.6 from there.

## Friendly model names

`opus-5.6`, `claude-opus-5.6`, `opus_5_6`, and
`anthropic/claude-opus-5-6` all resolve to `claude-opus-5-6`
automatically in the `claude_chat` backend; a Bedrock reference is
preserved as `global.anthropic.claude-opus-5-6`. Use the canonical ID
in configs so runs stay unambiguous.

## Cost sanity check

```python
from skillopt.model.opus_5_6 import estimate_cost_usd

# 1M input + 1M output tokens at list prices -> $24.00
estimate_cost_usd(1_000_000, 1_000_000)
```

`capabilities()` returns the same facts as structured data for run
metadata and dashboards.

## Sources

- [Claude Opus 5.6 overview](https://platform.claude.com/docs/en/models/opus-5-6/overview)
- [Migration guide](https://platform.claude.com/docs/en/models/opus-5-6/migration-guide)
- [Claude Opus 5.6 announcement](https://www.anthropic.com/claude/opus)

Checked 2026-12-23. If Anthropic changes a limit or a request rule,
update `skillopt/model/opus_5_6.py` first — the backends, presets,
and tests all derive from it.
