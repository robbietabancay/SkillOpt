"""Vesper Prompt Studio: preview + prompt API against the free engine."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from vesper_prompt.app import make_server


@pytest.fixture()
def studio():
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


def test_index_serves_the_prompt_studio(studio: str) -> None:
    with urllib.request.urlopen(studio + "/", timeout=10) as response:
        assert response.status == 200
        html = response.read().decode()
    assert "Prompt Studio" in html
    assert "/api/prompt" in html and "/api/preview" in html


def test_health_reports_free_mode(studio: str) -> None:
    status, payload = _request(studio, "GET", "/api/health")
    assert status == 200
    assert payload["app"] == "vesper_prompt"
    assert payload["agent"] == "Vesper"
    assert payload["mode"] == "free"
    assert payload["free"] is True


def test_preview_shows_exact_prompts_without_a_model_call(studio: str) -> None:
    status, payload = _request(
        studio, "POST", "/api/preview",
        {"task": "What is 6*7?", "context": "Arithmetic.", "role": "target"},
    )
    assert status == 200
    assert "Working with Claude Opus 5.6" in payload["system_prompt"]
    assert "## Task\nWhat is 6*7?" in payload["user_prompt"]
    assert "## Context\nArithmetic." in payload["user_prompt"]
    assert payload["model"] == "vesper-free-local"
    assert payload["effort"] == "medium"
    assert payload["free"] is True


def test_prompt_flow_runs_then_follows_up(studio: str) -> None:
    status, first = _request(
        studio, "POST", "/api/prompt",
        {"task": "What is 6*7?", "role": "target"},
    )
    assert status == 200
    assert first["turn"] == 1
    assert first["answer"] == "6*7 = 42"
    assert first["estimated_cost_usd"] == 0.0

    status, second = _request(
        studio, "POST", "/api/prompt",
        {"session_id": first["session_id"], "task": "And 8*9?"},
    )
    assert status == 200
    assert second["turn"] == 2
    assert second["answer"] == "8*9 = 72"


def test_history_inspection(studio: str) -> None:
    _, first = _request(studio, "POST", "/api/prompt", {"task": "What is 2+2?"})
    _, second = _request(
        studio, "POST", "/api/prompt",
        {"session_id": first["session_id"], "task": "And 3+3?"},
    )
    status, history = _request(
        studio, "GET", "/api/history?session_id=" + urllib.parse.quote(second["session_id"])
    )
    assert status == 200
    assert history["turns"] == 2
    assert [entry["role"] for entry in history["history"]] == [
        "user", "assistant", "user", "assistant",
    ]
    # History stores the built user prompt (task wrapped as "## Task").
    assert history["history"][0]["content"] == "## Task\nWhat is 2+2?"
    assert history["model"] == "vesper-free-local"


def test_history_unknown_session_404s(studio: str) -> None:
    status, _ = _request(studio, "GET", "/api/history?session_id=nope")
    assert status == 404


def test_prompt_validation(studio: str) -> None:
    assert _request(studio, "POST", "/api/prompt", {"task": "  "})[0] == 400
    assert _request(studio, "POST", "/api/prompt", {"task": "Hi", "role": "nope"})[0] == 400
    assert _request(studio, "POST", "/api/prompt", {"task": "Hi", "effort": "off"})[0] == 400
    assert _request(
        studio, "POST", "/api/prompt", {"task": "Hi", "max_output_tokens": 999_999}
    )[0] == 400
    assert _request(studio, "POST", "/api/preview", {"task": ""})[0] == 400


def test_config_change_starts_a_fresh_session(studio: str) -> None:
    _, first = _request(
        studio, "POST", "/api/prompt", {"task": "One", "role": "target"}
    )
    _, second = _request(
        studio, "POST", "/api/prompt",
        {"session_id": first["session_id"], "task": "Two", "role": "coding"},
    )
    assert second["turn"] == 1  # fresh agent on config change


def test_reset_forgets_the_session(studio: str) -> None:
    _, first = _request(studio, "POST", "/api/prompt", {"task": "One"})
    status, payload = _request(
        studio, "POST", "/api/reset", {"session_id": first["session_id"]}
    )
    assert status == 200 and payload["status"] == "ok"
    _, second = _request(
        studio, "POST", "/api/prompt",
        {"session_id": first["session_id"], "task": "Again"},
    )
    assert second["turn"] == 1


def test_demo_mode_server_answers(studio_free_unused=None) -> None:
    httpd = make_server("127.0.0.1", 0, mode="demo")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        status, health = _request(base, "GET", "/api/health")
        assert status == 200 and health["demo"] is True and health["mode"] == "demo"
        status, result = _request(base, "POST", "/api/prompt", {"task": "Hello?"})
        assert status == 200 and "Hello?" in result["answer"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
