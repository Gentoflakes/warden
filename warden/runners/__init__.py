"""Runner registry: one adapter per coding-agent CLI.

A runner needs to do exactly four things: check availability, list models,
run a prompt in a working directory, and stream what the agent is doing.
Everything vendor-specific (flags, output formats, quirks) lives inside the
adapter, never in the engine.
"""
from __future__ import annotations

from typing import Dict, List, Type

from .. import WardenError
from .base import AgentEvent, AgentResult, Runner
from .claude_code import ClaudeCodeRunner
from .codex import CodexRunner
from .cursor import CursorRunner
from .mock import MockRunner
from .opencode import OpenCodeRunner

RUNNERS: Dict[str, Type[Runner]] = {
    "claude": ClaudeCodeRunner,
    "codex": CodexRunner,
    "cursor": CursorRunner,
    "opencode": OpenCodeRunner,
    "mock": MockRunner,
}

# Probe order for runner:"auto" (mock is never auto-selected).
AUTO_ORDER = ("claude", "cursor", "codex", "opencode")


def get_runner(name: str, extra_args: List[str] | None = None) -> Runner:
    if name == "auto":
        for candidate in AUTO_ORDER:
            r = RUNNERS[candidate](extra_args=extra_args or [])
            if r.available():
                return r
        raise WardenError(
            "No coding-agent CLI found on PATH. Install one of: "
            "claude (Claude Code), cursor-agent, codex (Codex CLI), opencode. "
            "Or set runner:'mock' to try Warden without any API key."
        )
    if name not in RUNNERS:
        raise WardenError(f"Unknown runner '{name}'. Available: {', '.join(RUNNERS)}, auto")
    return RUNNERS[name](extra_args=extra_args or [])


__all__ = [
    "AgentEvent",
    "AgentResult",
    "Runner",
    "RUNNERS",
    "AUTO_ORDER",
    "get_runner",
]
