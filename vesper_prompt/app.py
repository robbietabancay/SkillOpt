"""Vesper Prompt Studio — a web app for prompting Vesper.

Deliberately dependency-free: ``http.server.ThreadingHTTPServer``
serves a single static page (``static/index.html``) and a small JSON
API that drives :class:`skillopt.agents.vesper.Vesper` directly.
Mode handling (``live`` / ``free`` / ``demo``) is shared with
``vesper_web`` so both front ends behave identically: auto mode is
``live`` only when a ``claude`` executable is on PATH, otherwise the
$0 local engine.

API
---
- ``GET  /``                 the prompt studio page
- ``GET  /api/health``       liveness + agent/model identity + mode
- ``POST /api/preview``      build (but do not send) the exact
  system/user prompts Vesper would use for a task
- ``POST /api/prompt``       run a first task or follow up a session
- ``GET  /api/history``      inspect a session's conversation history
  (pass ``?session_id=...``)
- ``POST /api/reset``        forget a session

Sessions are keyed by an opaque ``session_id``. Changing role,
effort, ``max_output_tokens``, or ``max_turns`` for an existing
session starts a fresh conversation (the system prompt is frozen
per conversation). Request bodies are size-capped and unknown
roles/efforts are rejected before any model call.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from skillopt.agents.vesper import (
    AGENT_NAME,
    AGENT_SLUG,
    Vesper,
    VesperError,
    create_vesper,
    create_vesper_free,
)
from skillopt.model.opus_5_6 import MODEL_ID, normalize_effort
from vesper_web.app import demo_transport, resolve_web_mode

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MAX_BODY_BYTES = 64 * 1024
_MAX_TEXT_CHARS = 20_000
_ROLES = ("optimizer", "target", "coding", "high_end")
_DEFAULT_MAX_OUTPUT_TOKENS = 32_768
_DEFAULT_MAX_TURNS = 10


class _Session:
    __slots__ = ("agent", "config")

    def __init__(self, agent: Vesper, config: tuple) -> None:
        self.agent = agent
        self.config = config


class PromptHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server holding Vesper prompt sessions."""

    daemon_threads = True

    def __init__(self, host: str, port: int, *, mode: str | None = None, demo: bool = False) -> None:
        super().__init__((host, port), _Handler)
        self.mode = mode or resolve_web_mode(demo=demo)
        self.demo = self.mode == "demo"
        self.sessions: dict[str, _Session] = {}
        self.lock = threading.Lock()

    def make_agent(
        self,
        role: str,
        effort: str | None,
        max_output_tokens: int,
        max_turns: int,
    ) -> Vesper:
        kwargs: dict[str, Any] = {
            "max_output_tokens": max_output_tokens,
            "max_turns": max_turns,
        }
        if effort:
            kwargs["effort"] = effort
        if self.mode == "free":
            return create_vesper_free(role, **kwargs)
        if self.mode == "demo":
            kwargs["transport"] = demo_transport
        return create_vesper(role, **kwargs)


class _Handler(BaseHTTPRequestHandler):
    server: PromptHTTPServer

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

    def _validate(self, body: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """Validate a prompt/preview body; return (parsed, error)."""
        task = str(body.get("task") or "").strip()
        if not task:
            return None, "task must not be empty"
        if len(task) > _MAX_TEXT_CHARS:
            return None, f"task exceeds {_MAX_TEXT_CHARS} characters"
        context = str(body.get("context") or "")
        if len(context) > _MAX_TEXT_CHARS:
            return None, f"context exceeds {_MAX_TEXT_CHARS} characters"
        role = str(body.get("role") or "target").strip().lower()
        if role not in _ROLES:
            return None, f"unknown role {role!r}; expected one of: {', '.join(_ROLES)}"
        effort: str | None = None
        if body.get("effort") not in (None, ""):
            try:
                effort = normalize_effort(body.get("effort"))
            except ValueError as exc:
                return None, str(exc)
        try:
            max_output_tokens = int(body.get("max_output_tokens") or _DEFAULT_MAX_OUTPUT_TOKENS)
            max_turns = int(body.get("max_turns") or _DEFAULT_MAX_TURNS)
        except (TypeError, ValueError):
            return None, "max_output_tokens and max_turns must be integers"
        return {
            "task": task,
            "context": context,
            "role": role,
            "effort": effort,
            "max_output_tokens": max_output_tokens,
            "max_turns": max_turns,
            "structured": bool(body.get("structured", False)),
        }, None

    # ── routing ─────────────────────────────────────────────────────────

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        parsed = urlparse(self.path)
        if parsed.path == "/":
            index = _STATIC_DIR / "index.html"
            if not index.is_file():
                self._send_json(500, {"error": "static/index.html is missing"})
                return
            self._send(200, index.read_bytes(), "text/html; charset=utf-8")
        elif parsed.path == "/api/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "agent": AGENT_NAME,
                    "agent_slug": AGENT_SLUG,
                    "app": "vesper_prompt",
                    "model": MODEL_ID,
                    "mode": self.server.mode,
                    "demo": self.server.demo,
                    "free": self.server.mode == "free",
                },
            )
        elif parsed.path == "/api/history":
            self._handle_history(parse_qs(parsed.query))
        else:
            self._send_json(404, {"error": f"unknown path: {parsed.path}"})

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        path = urlparse(self.path).path
        if path == "/api/preview":
            self._handle_preview()
        elif path == "/api/prompt":
            self._handle_prompt()
        elif path == "/api/reset":
            self._handle_reset()
        else:
            self._send_json(404, {"error": f"unknown path: {path}"})

    # ── handlers ─────────────────────────────────────────────────────────

    def _handle_preview(self) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"error": "request body must be a JSON object"})
            return
        parsed, error = self._validate(body)
        if error:
            self._send_json(400, {"error": error})
            return
        try:
            agent = self.server.make_agent(
                parsed["role"],
                parsed["effort"],
                parsed["max_output_tokens"],
                parsed["max_turns"],
            )
        except ValueError as exc:  # e.g. max_output_tokens over the ceiling
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(
            200,
            {
                "system_prompt": agent.system_prompt,
                "user_prompt": agent.build_user_prompt(parsed["task"], context=parsed["context"]),
                "model": agent.model,
                "effort": agent.effort,
                "role": parsed["role"],
                "mode": self.server.mode,
                "free": self.server.mode == "free",
            },
        )

    def _handle_prompt(self) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"error": "request body must be a JSON object"})
            return
        parsed, error = self._validate(body)
        if error:
            self._send_json(400, {"error": error})
            return
        config = (
            parsed["role"],
            parsed["effort"],
            parsed["max_output_tokens"],
            parsed["max_turns"],
        )
        session_id = str(body.get("session_id") or "").strip()
        with self.server.lock:
            session = self.server.sessions.get(session_id) if session_id else None
            if session is None or session.config != config:
                # New session, or a config change: the system prompt is
                # frozen per conversation, so start a fresh agent.
                session_id = session_id or uuid.uuid4().hex
                try:
                    agent = self.server.make_agent(
                        parsed["role"],
                        parsed["effort"],
                        parsed["max_output_tokens"],
                        parsed["max_turns"],
                    )
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self.server.sessions[session_id] = _Session(agent, config)
                session = self.server.sessions[session_id]
            try:
                if session.agent.turns_used == 0:
                    result = session.agent.run(
                        parsed["task"],
                        context=parsed["context"],
                        structured=parsed["structured"],
                    )
                else:
                    result = session.agent.follow_up(
                        parsed["task"], structured=parsed["structured"]
                    )
            except VesperError as exc:
                self._send_json(502, {"error": str(exc)})
                return
        payload = result.to_dict()
        payload["session_id"] = session_id
        payload["mode"] = self.server.mode
        payload["demo"] = self.server.demo
        self._send_json(200, payload)

    def _handle_history(self, query: dict[str, list[str]]) -> None:
        session_id = (query.get("session_id") or [""])[0].strip()
        with self.server.lock:
            session = self.server.sessions.get(session_id) if session_id else None
            if session is None:
                self._send_json(404, {"error": "unknown session"})
                return
            payload = {
                "session_id": session_id,
                "model": session.agent.model,
                "effort": session.agent.effort,
                "turns": session.agent.turns_used,
                "history": session.agent.history,
            }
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
) -> PromptHTTPServer:
    """Build (but do not start) a Vesper Prompt Studio server."""
    return PromptHTTPServer(host, port, demo=demo, mode=mode)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vesper_prompt",
        description="Prompt studio web app for Vesper, the Claude Opus 5.6 agent.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8001)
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
        f"Vesper Prompt Studio listening on http://{args.host}:{args.port} "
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
