"""Vesper Studio server — scene planning API for the creative studio.

The studio is client-side: the 3D renderer, video editor, and
prompt-to-video generator all run in the browser. This server only

- serves ``static/index.html`` / ``static/app.js``, and
- plans a scene spec from a prompt (``POST /api/scene``) and lists
  built-in scene presets (``GET /api/scenes``).

Planning is a small local keyword engine — no network, no model
call, $0.00. It returns the scene type, palette, and elements the
browser renderer needs, so a prompt like "a sunset over the ocean
with a lighthouse" becomes a renderable spec.
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MAX_BODY_BYTES = 64 * 1024

# scene -> (sky_top, sky_bottom, ground, accent)
_PALETTES: dict[str, tuple[str, str, str, str]] = {
    "sunset": ("#2b1055", "#ff7e5f", "#7a4a2b", "#ffcf7d"),
    "sunrise": ("#7db4e6", "#ffe29a", "#6b8e4e", "#ffd166"),
    "ocean": ("#0f4c75", "#3a9bd8", "#0b3d5c", "#7dd3fc"),
    "space": ("#050510", "#141428", "#1b1b2e", "#a5b4fc"),
    "city": ("#1a1a2e", "#4a4e69", "#2a2a35", "#ffd166"),
    "mountains": ("#8ecae6", "#e0fbfc", "#5a7d4a", "#ffffff"),
    "forest": ("#1b4332", "#74c69d", "#2d6a4f", "#b7e4c7"),
    "landscape": ("#74b9ff", "#dfeeff", "#7da45a", "#ffe29a"),
}

_SCENE_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    # Time-of-day wins over place: "a sunset over the ocean" is a sunset.
    ("sunset", ("sunset", "dusk", "evening")),
    ("sunrise", ("sunrise", "dawn", "morning")),
    # "moon" alone is only an element, not a space scene.
    ("space", ("space", "star", "galaxy", "rocket", "astronaut", "planet", "nebula")),
    ("ocean", ("ocean", "sea", "wave", "beach", "sail", "boat", "ship", "coast")),
    ("city", ("city", "skyline", "building", "downtown", "street", "neon")),
    ("mountains", ("mountain", "peak", "alps", "glacier", "snow")),
    ("forest", ("forest", "jungle", "trees", "pine", "woodland")),
]

_ELEMENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "sun": ("sun", "sunset", "sunrise", "golden"),
    "moon": ("moon",),
    "clouds": ("cloud", "sky"),
    "stars": ("star", "night", "space", "galaxy"),
    "waves": ("wave", "ocean", "sea"),
    "mountains": ("mountain", "peak"),
    "trees": ("tree", "forest", "pine"),
    "buildings": ("building", "city", "skyline", "house", "home"),
    "birds": ("bird", "birds", "seagull"),
    "ship": ("ship", "boat", "sail"),
    "rocket": ("rocket",),
    "lighthouse": ("lighthouse",),
    "lamp": ("lamp", "light", "neon"),
}

_COLOR_HINTS: dict[str, str] = {
    "red": "#ff5d5d", "orange": "#ff9f43", "purple": "#a55eea",
    "teal": "#2dd4bf", "green": "#51cf66", "blue": "#4dabf7",
    "pink": "#f783ac", "gold": "#ffd43b", "yellow": "#ffe066",
}

SCENE_PRESETS: list[dict[str, str]] = [
    {"name": "Sunset over the ocean", "prompt": "a sunset over the ocean with waves and clouds"},
    {"name": "Mountain dawn", "prompt": "mountains at sunrise with snow peaks and clouds"},
    {"name": "Neon city night", "prompt": "a neon city skyline at night with lamp lights"},
    {"name": "Deep space", "prompt": "a rocket flying through deep space with stars and a planet"},
    {"name": "Forest morning", "prompt": "a pine forest in the morning with birds and mist"},
    {"name": "Golden beach", "prompt": "a beach at sunset with a ship on the horizon"},
]


def plan_scene(prompt: str) -> dict[str, Any]:
    """Plan a renderable scene spec from a free-text prompt."""
    text = " " + prompt.strip().lower() + " "
    scene = "landscape"
    for candidate, keywords in _SCENE_KEYWORDS:
        if any(word in text for word in keywords):
            scene = candidate
            break
    sky_top, sky_bottom, ground, accent = _PALETTES[scene]
    for word, color in _COLOR_HINTS.items():
        if f" {word} " in text or text.strip().endswith(word):
            accent = color
            break
    elements = [
        name
        for name, keywords in _ELEMENT_KEYWORDS.items()
        if any(word in text for word in keywords)
    ]
    # Every scene needs something in the sky; fall back to clouds.
    if not any(element in {"sun", "moon", "stars", "clouds"} for element in elements):
        elements.append("clouds")
    title = " ".join(word.capitalize() for word in prompt.strip().split()[:6]) or "Untitled scene"
    return {
        "title": title,
        "prompt": prompt.strip(),
        "scene": scene,
        "palette": {
            "sky_top": sky_top,
            "sky_bottom": sky_bottom,
            "ground": ground,
            "accent": accent,
        },
        "elements": elements,
    }


class StudioHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server for the studio (no sessions needed)."""

    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    server: StudioHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        path = urlparse(self.path).path
        if path == "/":
            index = _STATIC_DIR / "index.html"
            if not index.is_file():
                self._send_json(500, {"error": "static/index.html is missing"})
                return
            self._send(200, index.read_bytes(), "text/html; charset=utf-8")
        elif path == "/app.js":
            script = _STATIC_DIR / "app.js"
            if not script.is_file():
                self._send_json(500, {"error": "static/app.js is missing"})
                return
            self._send(200, script.read_bytes(), "application/javascript; charset=utf-8")
        elif path == "/api/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "app": "vesper_studio",
                    "agent": "Vesper",
                    "mode": "local",
                    "free": True,
                    "cost_usd": 0.0,
                },
            )
        elif path == "/api/scenes":
            self._send_json(200, {"scenes": SCENE_PRESETS})
        else:
            self._send_json(404, {"error": f"unknown path: {path}"})

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        path = urlparse(self.path).path
        if path != "/api/scene":
            self._send_json(404, {"error": f"unknown path: {path}"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > _MAX_BODY_BYTES:
            self._send_json(400, {"error": "request body must be a JSON object"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "request body must be valid JSON"})
            return
        if not isinstance(body, dict) or not str(body.get("prompt") or "").strip():
            self._send_json(400, {"error": "prompt must not be empty"})
            return
        self._send_json(200, plan_scene(str(body["prompt"])))


def make_server(host: str, port: int) -> StudioHTTPServer:
    """Build (but do not start) a Vesper Studio server."""
    return StudioHTTPServer((host, port), _Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vesper_studio",
        description="Vesper Studio — 3D scenes, video editor, and prompt-to-video.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args(argv)
    server = make_server(args.host, args.port)
    print(
        f"Vesper Studio listening on http://{args.host}:{args.port} (local, $0.00)",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
