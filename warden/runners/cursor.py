"""cursor-agent adapter (Cursor CLI).

Verified against cursor-agent 2026.07: `-p/--print` for non-interactive use,
`--output-format stream-json` for structured streaming, `models` subcommand
for the live model list, `--mode plan` for read-only sessions, `-f/--force`
to allow commands in headless mode.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from typing import List, Optional

from ..events import compact_tool_arg
from .base import AgentEvent, OnEvent, Runner


class CursorRunner(Runner):
    name = "cursor"
    binary = "cursor-agent"
    # Concurrent session boots have been observed to stampede each other's
    # local bridge; space launches out.
    spawn_spacing_s = 5.0

    def list_models(self) -> List[str]:
        if not shutil.which(self.binary):
            return []
        try:
            out = subprocess.run(
                [self.binary, "models"], capture_output=True, text=True, timeout=60,
            ).stdout
        except Exception:
            return []
        models = []
        for ln in out.splitlines():
            ln = ln.strip()
            # Lines look like: "claude-opus-4-8-thinking-high - Opus 4.8 1M Thinking"
            if " - " in ln and not ln.lower().startswith(("available", "tip:")):
                slug = ln.split(" - ", 1)[0].strip()
                if slug and " " not in slug:
                    models.append(slug)
        return models

    def _command(self, prompt: str, model: str, readonly: bool) -> List[str]:
        cmd = [self.binary, "-p", "--output-format", "stream-json", "--trust"]
        if model:
            cmd += ["--model", model]
        if readonly:
            cmd += ["--mode", "plan"]
        else:
            cmd += ["--force"]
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
        elif t == "tool_call":
            # Shape: {"type":"tool_call","subtype":"started","tool_call":
            #   {"readToolCall":{"args":{"path":...}}, "toolCallId":...}}
            if obj.get("subtype") == "started":
                call = obj.get("tool_call") or {}
                name = "?"
                args = None
                for key, val in call.items():
                    if key.endswith("ToolCall") and isinstance(val, dict):
                        name = key[: -len("ToolCall")]
                        args = val.get("args")
                        break
                on_event(AgentEvent(kind="tool", tool=name, arg=compact_tool_arg(args)))
        elif t == "result":
            return obj.get("result", "") or ""
        return None
