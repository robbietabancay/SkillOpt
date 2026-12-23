"""Vesper web UI: HTTP API against the demo transport (no claude CLI)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from vesper_web.app import make_server, resolve_web_mode


@pytest.fixture()
def server():
    httpd = make_server("127.0.0.1", 0, demo=True)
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


def test_index_serves_the_vesper_page(server: str) -> None:
    with urllib.request.urlopen(server + "/", timeout=10) as response:
        assert response.status == 200
        html = response.read().decode()
    assert "Vesper" in html
    assert "/api/chat" in html
    assert "Claude Opus 5.6" in html


def test_health_reports_vesper_and_demo_mode(server: str) -> None:
    status, payload = _request(server, "GET", "/api/health")
    assert status == 200
    assert payload["agent"] == "Vesper"
    assert payload["model"] == "claude-opus-5-6"
    assert payload["demo"] is True


def test_capabilities_come_from_the_opus_5_6_registry(server: str) -> None:
    status, payload = _request(server, "GET", "/api/capabilities")
    assert status == 200
    assert payload["agent"] == "Vesper"
    assert payload["context_window_tokens"] == 1_000_000
    assert payload["max_output_tokens"] == 128_000
    assert payload["roles"] == ["optimizer", "target", "coding", "high_end"]
    assert "xhigh" in payload["efforts"]


def test_skill_endpoint_returns_the_seed_skill(server: str) -> None:
    status, payload = _request(server, "GET", "/api/skill")
    assert status == 200
    assert "Working with Claude Opus 5.6" in payload["skill"]


def test_chat_flow_runs_then_follows_up(server: str) -> None:
    status, first = _request(
        server, "POST", "/api/chat",
        {"message": "What is 6*7?", "role": "target", "effort": "high"},
    )
    assert status == 200
    assert first["turn"] == 1
    assert first["effort"] == "high"
    assert first["demo"] is True
    assert "6*7" in first["answer"]
    session_id = first["session_id"]
    assert session_id

    status, second = _request(
        server, "POST", "/api/chat",
        {"session_id": session_id, "message": "And 8*9?", "role": "target", "effort": "high"},
    )
    assert status == 200
    assert second["turn"] == 2
    assert "8*9" in second["answer"]


def test_chat_rejects_empty_and_bad_inputs(server: str) -> None:
    assert _request(server, "POST", "/api/chat", {"message": "  "})[0] == 400
    assert _request(server, "POST", "/api/chat", {"message": "Hi", "role": "nope"})[0] == 400
    assert _request(server, "POST", "/api/chat", {"message": "Hi", "effort": "off"})[0] == 400
    assert _request(server, "POST", "/api/chat", {"message": "x" * 20_001})[0] == 413


def test_role_change_starts_a_fresh_conversation(server: str) -> None:
    _, first = _request(server, "POST", "/api/chat", {"message": "One", "role": "target"})
    _, second = _request(
        server, "POST", "/api/chat",
        {"session_id": first["session_id"], "message": "Two", "role": "coding"},
    )
    # Role change recreates the agent, so this is turn 1 again.
    assert second["turn"] == 1
    assert second["session_id"] == first["session_id"]


def test_reset_forgets_the_session(server: str) -> None:
    _, first = _request(server, "POST", "/api/chat", {"message": "One"})
    status, payload = _request(
        server, "POST", "/api/reset", {"session_id": first["session_id"]}
    )
    assert status == 200
    assert payload["status"] == "ok"
    _, second = _request(
        server, "POST", "/api/chat",
        {"session_id": first["session_id"], "message": "Again"},
    )
    assert second["turn"] == 1


def test_unknown_paths_404(server: str) -> None:
    assert _request(server, "GET", "/nope")[0] == 404
    assert _request(server, "POST", "/api/nope", {})[0] == 404


# ── Mode resolution ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"live": True}, "live"),
        ({"free": True}, "free"),
        ({"demo": True, "has_claude": False}, "demo"),
        ({"has_claude": True}, "live"),
        ({"has_claude": False}, "free"),  # no CLI -> $0 local engine by default
        ({"live": True, "free": True}, "live"),
    ],
)
def test_resolve_web_mode(kwargs: dict, expected: str) -> None:
    assert resolve_web_mode(**kwargs) == expected


# ── Free mode ($0) ────────────────────────────────────────────────────────


@pytest.fixture()
def free_server():
    httpd = make_server("127.0.0.1", 0, mode="free")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def test_free_mode_health_and_chat_cost_nothing(free_server: str) -> None:
    status, health = _request(free_server, "GET", "/api/health")
    assert status == 200
    assert health["mode"] == "free"
    assert health["free"] is True
    assert health["demo"] is False

    status, first = _request(
        free_server, "POST", "/api/chat", {"message": "What is 6*7?"}
    )
    assert status == 200
    assert first["answer"] == "6*7 = 42"
    assert first["model"] == "vesper-free-local"
    assert first["free"] is True
    assert first["estimated_cost_usd"] == 0.0
    assert first["mode"] == "free"

    status, second = _request(
        free_server, "POST", "/api/chat",
        {"session_id": first["session_id"], "message": "100 km to miles"},
    )
    assert status == 200
    assert second["turn"] == 2
    assert "62.1371" in second["answer"]
    assert second["estimated_cost_usd"] == 0.0
