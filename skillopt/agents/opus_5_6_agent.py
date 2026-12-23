"""Backwards-compatible alias module for :mod:`skillopt.agents.vesper`.

The agent is now known by its name, **Vesper**. Import from
``skillopt.agents.vesper`` (or the ``skillopt.agents`` package) for new
code; this module re-exports the same objects so existing imports keep
working.
"""

from __future__ import annotations

from skillopt.agents.vesper import *  # noqa: F401,F403
from skillopt.agents.vesper import (  # noqa: F401
    AGENT_NAME,
    AGENT_SLUG,
    AgentResult,
    Opus56Agent,
    Opus56AgentError,
    Opus56AgentParseError,
    Vesper,
    VesperError,
    VesperParseError,
    create_opus_5_6_agent,
    create_vesper,
    extract_answer,
    extract_answer_tag,
    extract_json,
    main,
)

__all__ = [
    "AGENT_NAME",
    "AGENT_SLUG",
    "AgentResult",
    "Opus56Agent",
    "Opus56AgentError",
    "Opus56AgentParseError",
    "Vesper",
    "VesperError",
    "VesperParseError",
    "create_opus_5_6_agent",
    "create_vesper",
    "extract_answer",
    "extract_answer_tag",
    "extract_json",
    "main",
]
