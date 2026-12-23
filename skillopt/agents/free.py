"""Free, local, zero-cost answering engine for Vesper.

``free_local_transport`` implements the same transport protocol as the
Claude Code backend, but runs entirely in-process: no network, no
``claude`` CLI, no API key, and **$0.00 per call**. It is a small,
deterministic rule engine for the kinds of tasks that should never
need a frontier model — arithmetic, unit conversions, text utilities,
common code templates, and facts about Opus 5.6 / Vesper itself.

It is deliberately honest about its limits: anything needing real
reasoning falls back to a clear explanation of what free mode can do
and how to switch to the live Claude Code transport. Free mode never
pretends to be Opus 5.6 — the model ID is ``vesper-free-local`` and
reported costs are exactly zero.

Arithmetic is evaluated with a whitelist of AST node types (numbers,
``+ - * / // % **`` and parentheses). ``eval`` is never used.
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any

from skillopt.model.opus_5_6 import capabilities

FREE_MODEL_ID = "vesper-free-local"
"""Model ID reported for free-mode answers (local, not a cloud model)."""

__all__ = ["FREE_MODEL_ID", "free_local_transport"]

# ── Safe arithmetic ────────────────────────────────────────────────────────

_BINOPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
           ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
           ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
           ast.Pow: lambda a, b: a ** b}
_UNARYOPS = {ast.USub: lambda a: -a, ast.UAdd: lambda a: +a}


def _eval_node(node: ast.AST) -> float | int:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return _BINOPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARYOPS:
        return _UNARYOPS[type(node.op)](_eval_node(node.operand))
    raise ValueError("unsupported expression")


def safe_calculate(expression: str) -> float | int:
    """Evaluate an arithmetic expression or raise ``ValueError``."""
    tree = ast.parse(expression.replace("×", "*").replace("÷", "/"), mode="eval")
    result = _eval_node(tree)
    if isinstance(result, float) and result.is_integer():
        return int(result)
    return result


# ── Conversions ─────────────────────────────────────────────────────────────

_CONVERSIONS: dict[tuple[str, str], tuple[float, str]] = {
    ("km", "mi"): (0.621371, "miles"),
    ("mi", "km"): (1.60934, "kilometres"),
    ("kg", "lb"): (2.20462, "pounds"),
    ("lb", "kg"): (0.453592, "kilograms"),
    ("c", "f"): None,  # special-cased (affine)
    ("f", "c"): None,
    ("h", "min"): (60.0, "minutes"),
    ("min", "h"): (1 / 60, "hours"),
    ("s", "min"): (1 / 60, "minutes"),
    ("min", "s"): (60.0, "seconds"),
    ("mb", "kb"): (1024.0, "kilobytes"),
    ("kb", "mb"): (1 / 1024, "megabytes"),
    ("gb", "mb"): (1024.0, "megabytes"),
    ("mb", "gb"): (1 / 1024, "gigabytes"),
}
_UNIT_ALIASES = {
    "kilometre": "km", "kilometres": "km", "kilometer": "km", "kilometers": "km",
    "mile": "mi", "miles": "mi",
    "kilogram": "kg", "kilograms": "kg",
    "pound": "lb", "pounds": "lb", "lbs": "lb",
    "celsius": "c", "centigrade": "c", "fahrenheit": "f",
    "hour": "h", "hours": "h", "hr": "h", "hrs": "h",
    "minute": "min", "minutes": "min",
    "second": "s", "seconds": "s", "sec": "s", "secs": "s",
    "megabyte": "mb", "megabytes": "mb",
    "kilobyte": "kb", "kilobytes": "kb",
    "gigabyte": "gb", "gigabytes": "gb",
}


def _convert(text: str) -> str | None:
    match = re.search(
        r"(-?\d+(?:\.\d+)?)\s*([a-zA-Z]+)\s*(?:to|in|as)\s*([a-zA-Z]+)",
        text,
    )
    if not match:
        return None
    value, src, dst = float(match.group(1)), match.group(2).lower(), match.group(3).lower()
    src, dst = _UNIT_ALIASES.get(src, src), _UNIT_ALIASES.get(dst, dst)
    if (src, dst) == ("c", "f"):
        result = value * 9 / 5 + 32
        return f"{value:g}°C is {result:g}°F."
    if (src, dst) == ("f", "c"):
        result = (value - 32) * 5 / 9
        return f"{value:g}°F is {result:g}°C."
    entry = _CONVERSIONS.get((src, dst))
    if entry is None:
        return None
    factor, label = entry
    result = value * factor
    result_text = f"{result:,.4f}".rstrip("0").rstrip(".") if "." in f"{result:,.4f}" else f"{result:,.0f}"
    return f"{value:g} {src} = {result_text} {label}."


# ── Text utilities ──────────────────────────────────────────────────────────


def _quoted(text: str) -> str | None:
    match = re.search(r'"([^"]+)"|\'([^\']+)\'', text)
    if not match:
        return None
    return match.group(1) if match.group(1) is not None else match.group(2)


def _text_tool(text: str) -> str | None:
    quoted = _quoted(text)
    if quoted is None:
        return None
    lowered = text.lower()
    if "how many words" in lowered or "count words" in lowered or "word count" in lowered:
        return f'There are {len(quoted.split())} words in "{quoted}".'
    if "how many characters" in lowered or "character count" in lowered or "count characters" in lowered:
        return f'"{quoted}" has {len(quoted)} characters.'
    if lowered.startswith("reverse") or "reverse the" in lowered:
        return f'Reversed: "{quoted[::-1]}".'
    if "uppercase" in lowered or "upper case" in lowered:
        return f'Uppercase: "{quoted.upper()}".'
    if "lowercase" in lowered or "lower case" in lowered:
        return f'Lowercase: "{quoted.lower()}".'
    return None


# ── Code templates ─────────────────────────────────────────────────────────

_CODE_TEMPLATES: dict[str, str] = {
    "linked list": '''class Node:
    def __init__(self, value, next=None):
        self.value = value
        self.next = next


def reverse_linked_list(head):
    """Reverse a singly linked list in place; return the new head."""
    prev = None
    while head is not None:
        head.next, prev, head = prev, head, head.next
    return prev''',
    "fibonacci": '''def fibonacci(n):
    """Return the first n Fibonacci numbers as a list."""
    seq = []
    a, b = 0, 1
    for _ in range(n):
        seq.append(a)
        a, b = b, a + b
    return seq''',
    "fizzbuzz": '''def fizzbuzz(n):
    """Return the FizzBuzz sequence for 1..n."""
    out = []
    for i in range(1, n + 1):
        if i % 15 == 0:
            out.append("FizzBuzz")
        elif i % 3 == 0:
            out.append("Fizz")
        elif i % 5 == 0:
            out.append("Buzz")
        else:
            out.append(str(i))
    return out''',
    "factorial": '''def factorial(n):
    """Return n! (iterative; raises for negative n)."""
    if n < 0:
        raise ValueError("factorial is not defined for negative numbers")
    result = 1
    for i in range(2, n + 1):
        result *= i
    return result''',
    "palindrome": '''def is_palindrome(text):
    """True if text reads the same forwards and backwards (ignoring case)."""
    cleaned = "".join(ch.lower() for ch in text if ch.isalnum())
    return cleaned == cleaned[::-1]''',
    "reverse a list": '''def reverse_list(items):
    """Return a new list with the items in reverse order."""
    return items[::-1]''',
}


def _code_template(text: str) -> str | None:
    lowered = text.lower()
    if "write" not in lowered and "python" not in lowered and "function" not in lowered:
        return None
    for keyword, code in _CODE_TEMPLATES.items():
        if keyword in lowered:
            return f"Here is a Python implementation:\n\n```python\n{code}\n```"
    return None


# ── Knowledge ──────────────────────────────────────────────────────────────


def _knowledge(text: str) -> str | None:
    lowered = text.lower()
    caps = capabilities()
    if "what is vesper" in lowered or "who is vesper" in lowered:
        return (
            "Vesper is the Claude Opus 5.6 agent for SkillOpt: a long-running "
            "agent that carries a trainable skill, controls thinking depth "
            "with effort, and never edits conversation history. This free "
            "mode runs a local rule engine instead of the model — $0.00."
        )
    if "effort" in lowered:
        return (
            "Effort controls how deeply Opus 5.6 thinks: "
            + ", ".join(caps["efforts"])
            + f" (default {caps['default_effort']}). Thinking is always on "
            "and cannot be disabled — lower the effort instead of trying to "
            "turn thinking off."
        )
    if "thinking" in lowered:
        return (
            "Claude Opus 5.6 uses adaptive thinking, which is always on. "
            "Depth is set with effort (low/medium/high/xhigh/max); manual "
            "thinking budgets and disabled thinking are rejected with a 400."
        )
    if "retention" in lowered or "zdr" in lowered or "zero data" in lowered:
        return caps["data_retention_note"]
    if "price" in lowered or "cost" in lowered or "pricing" in lowered:
        return (
            f"Claude Opus 5.6 list prices are ${caps['input_price_per_mtok_usd']:g} "
            f"per MTok of input and ${caps['output_price_per_mtok_usd']:g} per MTok "
            f"of output. Free mode itself costs $0.00."
        )
    if "context" in lowered:
        return (
            f"Claude Opus 5.6 has a {caps['context_window_tokens']:,}-token context "
            f"window and a {caps['max_output_tokens']:,}-token maximum output. "
            f"Released {caps['released']}."
        )
    if "opus" in lowered:
        return (
            f"Claude Opus 5.6 ({caps['model_id']}) is Anthropic's frontier model "
            "for long-running agentic coding and knowledge work: 1M-token "
            "context, 128K-token output, adaptive thinking always on, "
            "default effort medium."
        )
    return None


def _fmt(value: float | int) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


# ── Dispatch ───────────────────────────────────────────────────────────────

_FALLBACK = (
    "I'm in free local mode — $0.00, no network, no API key. I can handle:\n"
    "• arithmetic — “What is 6*7?”, “What is 20% of 150?”, “square root of 144”\n"
    "• conversions — “100 km to miles”, “32 fahrenheit to celsius”\n"
    "• text tools — “How many words in 'hello world'?”, “Reverse 'abc'”\n"
    "• common Python code — linked list, fibonacci, fizzbuzz, factorial, palindrome\n"
    "• facts about Opus 5.6, effort, thinking, pricing, and retention\n\n"
    "For anything needing real reasoning, connect the claude CLI and run "
    "Vesper in live mode — free mode will not pretend to be Opus 5.6."
)


def _percentage(task: str) -> str | None:
    match = re.search(
        r"(-?\d+(?:\.\d+)?)\s*%\s*(?:of|from)\s+(-?\d+(?:\.\d+)?)",
        task,
        re.IGNORECASE,
    )
    if match:
        result = float(match.group(1)) / 100.0 * float(match.group(2))
        return f"{match.group(1)}% of {match.group(2)} = {_fmt(result)}"
    return None


def _square_root(task: str) -> str | None:
    match = re.search(
        r"square\s*root\s*(?:of\s*)?([-+\d.]+)", task, re.IGNORECASE
    )
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    if value < 0:
        return "Square roots of negative numbers are not real numbers."
    result = value ** 0.5
    return f"√{match.group(1).strip()} = {_fmt(result)}"


def _answer(task: str) -> str:
    text = task.strip()
    if re.match(r"(?i)^(hi|hello|hey|good (morning|evening|afternoon))\b", text):
        return "Hello! I'm Vesper in free local mode ($0.00). Try arithmetic, a "
        "conversion, a text tool, or ask about Opus 5.6."
    for handler in (_percentage, _square_root, _convert, _text_tool, _code_template, _knowledge):
        try:
            result = handler(text)
        except Exception:  # noqa: BLE001 - a bad handler must not kill the turn
            result = None
        if result:
            return result
    # Arithmetic: bare expression or "what is / calculate <expr>".
    match = re.search(
        r"(?:what\s+is|calculate|compute|evaluate)\s+([-+*/().×÷^%\s\d]+)",
        text,
        re.IGNORECASE,
    )
    if match:
        try:
            value = safe_calculate(match.group(1).strip())
        except Exception:  # noqa: BLE001
            value = None
        if value is not None:
            return f"{match.group(1).strip()} = {_fmt(value)}"
    bare = re.fullmatch(r"[-+*/().×÷^%\s\d]+", text)
    if bare and re.search(r"\d", text):
        try:
            value = safe_calculate(text)
        except Exception:  # noqa: BLE001
            value = None
        if value is not None:
            return f"{text.strip()} = {_fmt(value)}"
    # "And 3+3?", "so 12/4 please" — an expression embedded in a sentence.
    embedded = re.search(r"[-+*/().×÷^%\s\d]*\d\s*[-+*/×÷^%]\s*[-+*/().×÷^%\s\d]+", text)
    if embedded:
        candidate = embedded.group(0).strip()
        try:
            value = safe_calculate(candidate)
        except Exception:  # noqa: BLE001
            value = None
        if value is not None:
            return f"{candidate} = {_fmt(value)}"
    return _FALLBACK


def free_local_transport(**kwargs: Any) -> tuple[str, dict[str, int]]:
    """Zero-cost local transport (see module docstring).

    Accepts the standard transport protocol (``model``, ``messages``,
    ``reasoning_effort``, …) and returns ``(text, usage)``. The
    ``model`` argument is ignored: free mode always reports
    ``vesper-free-local`` via the agent, and costs exactly $0.00.
    """
    messages = kwargs.get("messages") or []
    last_user = ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            last_user = str(message.get("content", ""))
            break
    if "single JSON object" in last_user:
        # Structured requests: strip the agent's JSON instruction, then
        # answer as JSON so structured parsing still succeeds.
        task = last_user.split("\n\nRespond with a single JSON object")[0]
        answer = _answer(task)
        text = json.dumps({"answer": answer, "mode": "free", "model": FREE_MODEL_ID})
    else:
        answer = _answer(last_user)
        # Full text plus an <answer> block, so the agent's answer
        # extraction (and the web UI) gets the concise result.
        text = f"{answer}\n\n<answer>{answer}</answer>"
    usage = {
        "prompt_tokens": max(1, len(last_user) // 4),
        "completion_tokens": max(1, len(text) // 4),
        "total_tokens": max(1, (len(last_user) + len(text)) // 4),
    }
    return text, usage
