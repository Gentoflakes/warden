"""OpenCode adapter (model-agnostic, BYOK, local models).

Uses `opencode run` for non-interactive execution and `opencode models` for
the live model list (slugs look like `anthropic/claude-sonnet-5`). Output is
plain text; tool activity is not separately structured, so observability for
this runner is text-tail only.
"""
from __future__ import annotations

import shutil
import subprocess
from typing import List, Optional

from .base import AgentEvent, OnEvent, Runner


class OpenCodeRunner(Runner):
    name = "opencode"
    binary = "opencode"

    def list_models(self) -> List[str]:
        if not shutil.which(self.binary):
            return []
        try:
            out = subprocess.run(
                [self.binary, "models"], capture_output=True, text=True, timeout=60,
            ).stdout
        except Exception:
            return []
        return [ln.strip() for ln in out.splitlines() if "/" in ln and " " not in ln.strip()]

    def _command(self, prompt: str, model: str, readonly: bool) -> List[str]:
        cmd = [self.binary, "run"]
        if model:
            cmd += ["--model", model]
        if readonly:
            # OpenCode's plan agent is read-only by construction.
            cmd += ["--agent", "plan"]
        cmd += self.extra_args
        cmd.append(prompt)
        return cmd

    def _parse_line(self, line: str, on_event: OnEvent) -> Optional[str]:
        on_event(AgentEvent(kind="text", text=line + "\n"))
        return None
