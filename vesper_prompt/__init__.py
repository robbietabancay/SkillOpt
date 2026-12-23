"""Prompt studio web app for Vesper, the Claude Opus 5.6 agent.

A dependency-free (stdlib HTTP server + single static page) front end
whose whole job is prompting Vesper: compose a task, preview exactly
what system/user prompts the agent will send, run it, follow up, and
inspect the raw result and conversation history.

    python -m vesper_prompt --host 0.0.0.0 --port 8001 [--free|--live|--demo]
"""
