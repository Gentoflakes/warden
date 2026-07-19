"""Codex CLI adapter.

Uses `codex exec --json`, which streams JSONL events. Codex sandboxes shell
commands by default; workers get workspace-write so they can edit and commit
inside their dedicated worktree.
"""
from __future__ import annotations

import json
from typing import List, Optional

from ..events import compact_tool_arg
from .base import AgentEvent, OnEvent, Runner

KNOWN_MODELS = [
    "gpt-5.3-codex", "gpt-5.2-codex", "gpt-5.1-codex-max",
    "gpt-5.3-codex-high", "gpt-5.2-codex-high",
    "o4-mini", "gpt-5.1-codex-mini",
]


class CodexRunner(Runner):
    name = "codex"
    binary = "codex"

    def list_models(self) -> List[str]:
        return list(KNOWN_MODELS)

    def _command(self, prompt: str, model: str, readonly: bool) -> List[str]:
        cmd = [self.binary, "exec", "--json", "--skip-git-repo-check"]
        if model:
            cmd += ["--model", model]
        if readonly:
            cmd += ["--sandbox", "read-only"]
        else:
            cmd += ["--full-auto"]
        cmd += self.extra_args
        # "-" is codex's explicit read-the-prompt-from-stdin marker.
        cmd.append(prompt if prompt else "-")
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
        # Codex JSONL: {"msg": {"type": "agent_message", "message": ...}} and
        # exec_command_begin / patch_apply_begin tool events; shapes vary by
        # version, so parse defensively.
        msg = obj.get("msg") or obj
        t = msg.get("type", "")
        if t in ("agent_message", "agent_message_delta"):
            text = msg.get("message") or msg.get("delta") or ""
            if text:
                on_event(AgentEvent(kind="text", text=str(text)))
            if t == "agent_message":
                return str(text)
        elif t in ("exec_command_begin", "shell_command_begin"):
            on_event(AgentEvent(kind="tool", tool="shell",
                                arg=compact_tool_arg({"command": " ".join(msg.get("command", []))
                                                      if isinstance(msg.get("command"), list)
                                                      else str(msg.get("command", ""))})))
        elif t in ("patch_apply_begin", "apply_patch_begin"):
            on_event(AgentEvent(kind="tool", tool="edit", arg=""))
        elif t == "task_complete":
            return str(msg.get("last_agent_message", "") or "")
        return None
