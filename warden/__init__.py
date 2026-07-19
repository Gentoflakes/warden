"""Warden - audit-gated multi-agent orchestration for coding agents.

Plan work as a dependency DAG of *units* (goal + declared file scope + verify
commands), run each unit as an isolated coding agent in its own git worktree,
gate every result behind deterministic verify commands AND an independent
read-only audit agent, and watch everything live on a local dashboard.

Runner-agnostic: the same manifest runs on Claude Code, Codex CLI,
cursor-agent, OpenCode, or a deterministic mock (no API key needed).
"""

__version__ = "0.2.0"


class WardenError(Exception):
    """User-facing error: message is printed without a traceback."""
