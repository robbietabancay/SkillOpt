"""Unified Vesper App: every workspace served from one server."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from vesper_app.app import make_server


@pytest.fixture()
def app():
    httpd = make_server("127.0.0.1", 0, mode="free")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def _request(base: str, method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_index_and_script_serve_the_unified_shell(app: str) -> None:
    with urllib.request.urlopen(app + "/", timeout=10) as response:
        assert response.status == 200
        html = response.read().decode()
    for view in ("Chat &amp; Prompt", "3D Studio", "Video Editor", "Prompt to Video"):
        assert view in html
    with urllib.request.urlopen(app + "/app.js", timeout=10) as response:
        assert response.status == 200
        js = response.read().decode()
    # All four workspaces ship in the one script.
    assert "drawScene" in js and "draw3D" in js and "drawEditor" in js


def test_health_reports_unified_app(app: str) -> None:
    status, payload = _request(app, "GET", "/api/health")
    assert status == 200
    assert payload["app"] == "vesper_app"
    assert payload["agent"] == "Vesper"
    assert payload["mode"] == "free"
    assert payload["free"] is True


def test_capabilities_and_skill(app: str) -> None:
    status, caps = _request(app, "GET", "/api/capabilities")
    assert status == 200 and caps["context_window_tokens"] == 1_000_000
    status, skill = _request(app, "GET", "/api/skill")
    assert status == 200 and "Working with Claude Opus 5.6" in skill["skill"]


def test_chat_and_prompt_share_one_session(app: str) -> None:
    # A chat message and a prompt send continue the same conversation.
    status, first = _request(app, "POST", "/api/chat", {"message": "What is 6*7?"})
    assert status == 200 and first["turn"] == 1
    status, second = _request(
        app, "POST", "/api/prompt",
        {"session_id": first["session_id"], "task": "And 8*9?"},
    )
    assert status == 200 and second["turn"] == 2
    assert second["answer"] == "8*9 = 72"


def test_preview_does_not_create_a_session(app: str) -> None:
    status, payload = _request(
        app, "POST", "/api/preview", {"task": "What is 6*7?", "context": "Math."}
    )
    assert status == 200
    assert payload["system_prompt"].startswith("# System")
    assert payload["user_prompt"] == "## Context\nMath.\n\n## Task\nWhat is 6*7?"
    assert "session_id" not in payload


def test_history_and_reset(app: str) -> None:
    _, first = _request(app, "POST", "/api/chat", {"message": "What is 2+2?"})
    status, history = _request(
        app, "GET", "/api/history?session_id=" + urllib.parse.quote(first["session_id"])
    )
    assert status == 200 and history["turns"] == 1
    assert len(history["history"]) == 2
    status, payload = _request(
        app, "POST", "/api/reset", {"session_id": first["session_id"]}
    )
    assert status == 200 and payload["status"] == "ok"
    assert _request(
        app, "GET", "/api/history?session_id=" + urllib.parse.quote(first["session_id"])
    )[0] == 404


def test_profile_and_verify_are_exposed(app: str) -> None:
    status, first = _request(
        app, "POST", "/api/prompt",
        {"task": "What is 6*7?", "role": "high_end", "verify": True},
    )
    assert status == 200
    assert first["effort"] == "xhigh" and first["verified"] is True
    assert first["session_cost_usd"] == 0.0 and first["free"] is True
    status, profile = _request(
        app, "GET", "/api/profile?session_id=" + urllib.parse.quote(first["session_id"])
    )
    assert status == 200
    assert profile["profile"]["role"] == "high_end"
    assert profile["profile"]["max_output_tokens"] == 128_000
    assert profile["profile"]["remaining_turns"] == 24
    assert profile["summary"]["turns"] == 1
    assert profile["export"]["history"]
    status, history = _request(
        app, "GET", "/api/history?session_id=" + urllib.parse.quote(first["session_id"])
    )
    assert status == 200 and "profile" in history and "summary" in history
    # high_end without explicit limits uses the full profile, not 32K/10.
    status, preview = _request(app, "POST", "/api/preview", {"task": "Hi", "role": "high_end"})
    assert status == 200
    assert preview["max_output_tokens"] == 128_000 and preview["max_turns"] == 25


def test_scene_api_for_prompt_to_video(app: str) -> None:
    status, payload = _request(
        app, "POST", "/api/scene",
        {"prompt": "a neon city skyline at night with a moon"},
    )
    assert status == 200 and payload["scene"] == "city"
    status, presets = _request(app, "GET", "/api/scenes")
    assert status == 200 and len(presets["scenes"]) >= 4
    assert _request(app, "POST", "/api/scene", {"prompt": " "})[0] == 400


def test_validation(app: str) -> None:
    assert _request(app, "POST", "/api/chat", {"message": " "})[0] == 400
    assert _request(app, "POST", "/api/prompt", {"task": "Hi", "role": "nope"})[0] == 400
    assert _request(app, "POST", "/api/prompt", {"task": "Hi", "effort": "off"})[0] == 400
    assert _request(app, "GET", "/nope")[0] == 404
