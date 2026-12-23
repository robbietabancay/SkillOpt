"""Reusable agents built on SkillOpt's model backends.

Agents own conversation policy (skill, effort, history, parsing);
backends in :mod:`skillopt.model` only transport a single call.

The flagship agent is **Vesper**, the Claude Opus 5.6 agent
(``skillopt.agents.vesper``).
"""

from __future__ import annotations

from skillopt.agents.vesper import (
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
    create_vesper_free,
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
    "create_vesper_free",
]
