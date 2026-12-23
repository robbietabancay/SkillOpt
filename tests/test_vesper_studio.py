"""Vesper Studio: scene planning API (rendering is client-side)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from vesper_studio.app import make_server, plan_scene


@pytest.fixture()
def studio():
    httpd = make_server("127.0.0.1", 0)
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


# ── Planner unit tests ───────────────────────────────────────────────────


def test_plan_scene_detects_ocean_sunset() -> None:
    spec = plan_scene("a sunset over the ocean with waves and clouds")
    assert spec["scene"] == "sunset"
    assert "waves" in spec["elements"]
    assert "clouds" in spec["elements"]
    assert spec["palette"]["sky_bottom"] == "#ff7e5f"


def test_plan_scene_detects_space_and_color_hint() -> None:
    spec = plan_scene("a purple rocket flying through deep space with stars")
    assert spec["scene"] == "space"
    assert "rocket" in spec["elements"]
    assert spec["palette"]["accent"] == "#a55eea"  # purple hint


def test_plan_scene_defaults_to_landscape_with_sky() -> None:
    spec = plan_scene("something calm")
    assert spec["scene"] == "landscape"
    assert "clouds" in spec["elements"]  # fallback sky element


def test_plan_scene_city_and_moon() -> None:
    spec = plan_scene("a neon city skyline at night with a moon")
    assert spec["scene"] == "city"
    assert "buildings" in spec["elements"]
    assert "moon" in spec["elements"]


# ── HTTP API ─────────────────────────────────────────────────────────────


def test_index_and_app_js_serve(studio: str) -> None:
    with urllib.request.urlopen(studio + "/", timeout=10) as response:
        assert response.status == 200
        assert "Vesper Studio" in response.read().decode()
    with urllib.request.urlopen(studio + "/app.js", timeout=10) as response:
        assert response.status == 200
        assert "drawScene" in response.read().decode()


def test_health_reports_local_free(studio: str) -> None:
    status, payload = _request(studio, "GET", "/api/health")
    assert status == 200
    assert payload == {
        "status": "ok",
        "app": "vesper_studio",
        "agent": "Vesper",
        "mode": "local",
        "free": True,
        "cost_usd": 0.0,
    }


def test_scenes_presets(studio: str) -> None:
    status, payload = _request(studio, "GET", "/api/scenes")
    assert status == 200
    names = [scene["name"] for scene in payload["scenes"]]
    assert "Sunset over the ocean" in names
    assert all("prompt" in scene for scene in payload["scenes"])


def test_scene_endpoint_plans(studio: str) -> None:
    status, payload = _request(
        studio, "POST", "/api/scene",
        {"prompt": "mountains at sunrise with snow peaks and clouds"},
    )
    assert status == 200
    # Time-of-day wins over place; mountains still render as an element.
    assert payload["scene"] == "sunrise"
    assert "mountains" in payload["elements"]


def test_scene_endpoint_rejects_empty_prompt(studio: str) -> None:
    assert _request(studio, "POST", "/api/scene", {"prompt": "  "})[0] == 400
    assert _request(studio, "POST", "/api/scene", {})[0] == 400


def test_unknown_paths_404(studio: str) -> None:
    assert _request(studio, "GET", "/nope")[0] == 404
    assert _request(studio, "POST", "/api/nope", {})[0] == 404
