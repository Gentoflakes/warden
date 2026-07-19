"""Claude Code adapter.

Uses `claude -p --output-format stream-json --verbose`, which emits one JSON
object per line: system/init, assistant messages (with tool_use blocks), and
a final {"type":"result"} object carrying the result text.

Claude Code has no model-list subcommand; a curated list of current aliases
and slugs backs fuzzy resolution, and unknown names pass through verbatim so
new models work the day they ship.
"""
from __future__ import annotations

import json
from typing import List, Optional

from ..events import compact_tool_arg
from .base import AgentEvent, OnEvent, Runner

KNOWN_MODELS = [
    "opus", "sonnet", "haiku",
    "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-5",
    "claude-sonnet-5", "claude-sonnet-4-6", "claude-sonnet-4-5",
    "claude-haiku-4-5",
]


class ClaudeCodeRunner(Runner):
    name = "claude"
    binary = "claude"

    def list_models(self) -> List[str]:
        return list(KNOWN_MODELS)

    def _command(self, prompt: str, model: str, readonly: bool) -> List[str]:
        cmd = [self.binary, "-p", "--output-format", "stream-json", "--verbose"]
        if model:
            cmd += ["--model", model]
        if readonly:
            cmd += ["--permission-mode", "plan"]
        else:
            # Workers run unattended inside a dedicated worktree; edits and
            # commands inside that sandbox are the whole point.
            cmd += ["--permission-mode", "acceptEdits", "--allowedTools", "Bash,Edit,Write,Read,Glob,Grep"]
        cmd += self.extra_args
        cmd.append(prompt)
        return cmd

    def _parse_line(self, line: str, on_event: OnEvent) -> Optional[str]:
        line = line.strip()
        if not line:
            return None
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            on_event(AgentEvent(kind="text", text=line + "\n"))
            return None
        t = obj.get("type", "")
        if t == "assistant":
            for block in (obj.get("message") or {}).get("content") or []:
                if block.get("type") == "text" and block.get("text"):
                    on_event(AgentEvent(kind="text", text=block["text"]))
                elif block.get("type") == "tool_use":
                    on_event(AgentEvent(kind="tool", tool=block.get("name", "?"),
                                        arg=compact_tool_arg(block.get("input"))))
        elif t == "result":
            return obj.get("result", "") or ""
        return None
