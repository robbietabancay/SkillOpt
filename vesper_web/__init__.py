"""Web UI for Vesper, the Claude Opus 5.6 agent.

Stdlib-only (``http.server`` + a single static page), so it runs
without the optional Gradio WebUI extra:

    python -m vesper_web --host 0.0.0.0 --port 8000 [--demo]
"""
