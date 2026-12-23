"""Vesper Studio — 3D scenes, video editing, and prompt-to-video.

A dependency-free web app (stdlib HTTP server + static page). All
rendering happens in the browser: a software 3D renderer, a canvas
video editor with WebM export, and a procedural prompt-to-video
generator. The backend only plans scenes from prompts, so the whole
studio runs locally at $0.00:

    python -m vesper_studio --host 0.0.0.0 --port 8002
"""
