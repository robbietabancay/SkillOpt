"""Vesper App — one web app for Vesper, the Claude Opus 5.6 agent.

Merges the former standalone front ends (``vesper_web`` chat,
``vesper_prompt`` prompt studio, ``vesper_studio`` creative studio)
into a single shell with one session store and one serving mode:

- Chat & Prompt — compose, preview, and send prompts to Vesper
- 3D Studio — dependency-free software 3D renderer
- Video Editor — trim, overlay, filter, export WebM in the browser
- Prompt to Video — procedural scenes from a text prompt

Stdlib-only (``http.server`` + static page). Modes: ``live`` (Claude
CLI), ``free`` ($0 local engine — auto-selected when no ``claude``
executable is on PATH), and ``demo`` (canned answers).

    python -m vesper_app --host 0.0.0.0 --port 8000 [--free|--live|--demo]
"""
