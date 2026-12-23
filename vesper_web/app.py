"""Vesper web server — a chat UI for the Claude Opus 5.6 agent.

Deliberately dependency-free: ``http.server.ThreadingHTTPServer``
serves a single static page (``static/index.html``) and a small JSON
API that drives :class:`skillopt.agents.vesper.Vesper` directly.

API
---
- ``GET  /``                 the chat page
- ``GET  /api/health``       liveness + agent/model identity + demo flag
- ``GET  /api/capabilities`` Opus 5.6 facts from ``skillopt.model.opus_5_6``
- ``GET  /api/skill``        the seed skill Vesper carries by default
- ``POST /api/chat``         run a first task or follow up a session
- ``POST /api/reset``        forget a session

Conversations are keyed by an opaque ``session_id`` issued by the
server. Changing ``role`` or ``effort`` for an existing session
starts a fresh conversation (the system prompt is frozen per
conversation).

Modes (see :func:`resolve_web_mode`):
- ``live`` — real Claude Opus 5.6 through the ``claude`` CLI. Billed
  by the user's Claude subscription/API arrangement.
- ``free`` — the local zero-cost engine in ``skillopt.agents.free``:
  no network, no API key, no CLI, exactly $0.00 per turn. Answers
  arithmetic, conversions, text tools, common code templates, and
  Opus 5.6 facts; anything harder gets an honest fallback.
- ``demo`` — deterministic canned answers (``--demo`` /
  ``VESPER_DEMO=1``), for exercising the UI only.

Auto mode (the default) uses ``live`` only when a ``claude``
executable is on PATH, otherwise ``free`` — so the web UI is useful
and cost-free out of the box.

Security notes: request bodies are size-capped, messages are length
capped, unknown roles/efforts are rejected before any model call, and
the server never writes files or shells out itself (the real
transport goes through the existing Claude Code backend).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from skillopt.agents.vesper import (
    AGENT_NAME,
    AGENT_SLUG,
    Vesper,
    VesperError,
    create_vesper,
    create_vesper_free,
)
from skillopt.model.opus_5_6 import (
    MODEL_ID,
    VALID_EFFORTS,
    normalize_effort,
)
from skillopt.model.opus_5_6 import capabilities as opus_capabilities

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MAX_BODY_BYTES = 64 * 1024
_MAX_MESSAGE_CHARS = 20_000
_ROLES = ("optimizer", "target", "coding", "high_end")


def resolve_web_mode(
    *,
    demo: bool = False,
    free: bool = False,
    live: bool = False,
    has_claude: bool | None = None,
) -> str:
    """Pick a serving mode: explicit flags win, auto prefers live only
    when the ``claude`` CLI exists, otherwise the $0 local engine."""
    if live:
        return "live"
    if free:
        return "free"
    if demo:
        return "demo"
    if has_claude is None:
        has_claude = shutil.which("claude") is not None
    return "live" if has_claude else "free"


def demo_transport(**kwargs: Any) -> tuple[str, dict[str, int]]:
    """Deterministic offline transport for ``--demo`` mode.

    Echoes the last user message back as a labelled demo answer and
    invents plausible usage numbers, so the UI can be exercised end to
    end without a ``claude`` CLI or API key. Never used by default.
    """
    messages = kwargs.get("messages") or []
    last_user = ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            last_user = str(message.get("content", ""))
            break
    effort = str(kwargs.get("reasoning_effort") or "medium")
    task = last_user.strip().splitlines()[-1][:240] if last_user.strip() else "(empty task)"
    if "single JSON object" in last_user:
        text = json.dumps({"answer": f"[demo/{effort}] {task}", "demo": True})
    else:
        text = (
            f"[Vesper demo — no live model call]\n"
            f"Model: {kwargs.get('model') or MODEL_ID} · effort: {effort}\n\n"
            f"You asked: {task}\n\n"
            f"<answer>[demo/{effort}] {task}</answer>"
        )
    return text, {
        "prompt_tokens": max(1, len(last_user) // 4),
        "completion_tokens": max(1, len(text) // 4),
        "total_tokens": max(1, (len(last_user) + len(text)) // 4),
    }


class _Session:
    __slots__ = ("agent", "role", "effort")

    def __init__(self, agent: Vesper, role: str, effort: str | None) -> None:
        self.agent = agent
        self.role = role
        self.effort = effort


class VesperHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server holding Vesper sessions."""

    daemon_threads = True

    def __init__(
        self,
        host: str,
        port: int,
        *,
        demo: bool = False,
        mode: str | None = None,
    ) -> None:
        super().__init__((host, port), _Handler)
        self.mode = mode or resolve_web_mode(demo=demo)
        self.demo = self.mode == "demo"
        self.sessions: dict[str, _Session] = {}
        self.lock = threading.Lock()

    def make_agent(self, role: str, effort: str | None) -> Vesper:
        kwargs: dict[str, Any] = {}
        if effort:
            kwargs["effort"] = effort
        if self.mode == "free":
            return create_vesper_free(role, **kwargs)
        if self.mode == "demo":
            kwargs["transport"] = demo_transport
        return create_vesper(role, **kwargs)


class _Handler(BaseHTTPRequestHandler):
    server: VesperHTTPServer

    # Keep preview logs readable; errors still go through _send_json.
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    # ── helpers ──────────────────────────────────────────────────────────

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def _read_json_body(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > _MAX_BODY_BYTES:
            return None
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    # ── routing ─────────────────────────────────────────────────────────

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        path = urlparse(self.path).path
        if path == "/":
            index = _STATIC_DIR / "index.html"
            if not index.is_file():
                self._send_json(500, {"error": "static/index.html is missing"})
                return
            self._send(200, index.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "agent": AGENT_NAME,
                    "agent_slug": AGENT_SLUG,
                    "model": MODEL_ID,
                    "mode": self.server.mode,
                    "demo": self.server.demo,
                    "free": self.server.mode == "free",
                },
            )
        elif path == "/api/capabilities":
            payload = opus_capabilities()
            payload["agent"] = AGENT_NAME
            payload["roles"] = list(_ROLES)
            payload["efforts"] = list(VALID_EFFORTS)
            self._send_json(200, payload)
        elif path == "/api/skill":
            # Vesper's default skill, without making a model call.
            agent = self.server.make_agent("target", None)
            self._send_json(200, {"agent": AGENT_NAME, "skill": agent.skill})
        else:
            self._send_json(404, {"error": f"unknown path: {path}"})

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        path = urlparse(self.path).path
        if path == "/api/chat":
            self._handle_chat()
        elif path == "/api/reset":
            self._handle_reset()
        else:
            self._send_json(404, {"error": f"unknown path: {path}"})

    # ── chat ─────────────────────────────────────────────────────────────

    def _handle_chat(self) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"error": "request body must be a JSON object"})
            return
        message = str(body.get("message") or "").strip()
        if not message:
            self._send_json(400, {"error": "message must not be empty"})
            return
        if len(message) > _MAX_MESSAGE_CHARS:
            self._send_json(413, {"error": f"message exceeds {_MAX_MESSAGE_CHARS} characters"})
            return
        context = str(body.get("context") or "")
        if len(context) > _MAX_MESSAGE_CHARS:
            self._send_json(413, {"error": f"context exceeds {_MAX_MESSAGE_CHARS} characters"})
            return
        role = str(body.get("role") or "target").strip().lower()
        if role not in _ROLES:
            self._send_json(
                400, {"error": f"unknown role {role!r}; expected one of: {', '.join(_ROLES)}"}
            )
            return
        effort: str | None = None
        if body.get("effort") not in (None, ""):
            try:
                effort = normalize_effort(body.get("effort"))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
        structured = bool(body.get("structured", False))
        session_id = str(body.get("session_id") or "").strip()

        with self.server.lock:
            session = self.server.sessions.get(session_id) if session_id else None
            if session is None or session.role != role or session.effort != effort:
                # New session, or a role/effort change: the system prompt
                # is frozen per conversation, so start a fresh agent.
                session_id = session_id or uuid.uuid4().hex
                self.server.sessions[session_id] = _Session(
                    self.server.make_agent(role, effort), role, effort
                )
                session = self.server.sessions[session_id]
            try:
                if session.agent.turns_used == 0:
                    result = session.agent.run(
                        message, context=context, structured=structured
                    )
                else:
                    result = session.agent.follow_up(message, structured=structured)
            except VesperError as exc:
                self._send_json(502, {"error": str(exc)})
                return
        payload = result.to_dict()
        payload["session_id"] = session_id
        payload["mode"] = self.server.mode
        payload["demo"] = self.server.demo
        self._send_json(200, payload)

    def _handle_reset(self) -> None:
        body = self._read_json_body() or {}
        session_id = str(body.get("session_id") or "").strip()
        if session_id:
            with self.server.lock:
                self.server.sessions.pop(session_id, None)
        self._send_json(200, {"status": "ok", "session_id": session_id})


def make_server(
    host: str, port: int, *, demo: bool = False, mode: str | None = None
) -> VesperHTTPServer:
    """Build (but do not start) a Vesper web server.

    ``mode`` is ``live`` | ``free`` | ``demo``; ``demo=True`` is kept
    for backwards compatibility. ``mode=None`` auto-resolves via
    :func:`resolve_web_mode` (live only if ``claude`` is on PATH).
    """
    return VesperHTTPServer(host, port, demo=demo, mode=mode)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vesper_web",
        description="Web UI for Vesper, the Claude Opus 5.6 agent.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--mode",
        choices=["auto", "live", "free", "demo"],
        default="auto",
        help="serving mode: live (claude CLI), free ($0 local engine), "
        "demo (canned answers), or auto (live if claude is on PATH, else free)",
    )
    parser.add_argument("--live", action="store_true", help="force live Claude Code mode")
    parser.add_argument("--free", action="store_true", help="force the $0 local engine")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="answer with the deterministic demo transport (no claude CLI needed)",
    )
    args = parser.parse_args(argv)
    if args.mode != "auto":
        mode = args.mode
    else:
        mode = resolve_web_mode(
            demo=args.demo
            or os.environ.get("VESPER_DEMO", "").strip().lower() in {"1", "true", "yes"},
            free=args.free
            or os.environ.get("VESPER_FREE", "").strip().lower() in {"1", "true", "yes"},
            live=args.live,
        )
    server = make_server(args.host, args.port, mode=mode)
    labels = {
        "live": "Claude Code transport",
        "free": "$0 local engine",
        "demo": "demo transport",
    }
    print(
        f"Vesper web UI listening on http://{args.host}:{args.port} "
        f"({labels[server.mode]})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
