"""The Runner contract every adapter implements."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional


@dataclass
class AgentEvent:
    """One observable step of a running agent."""
    kind: str          # "text" | "tool"
    text: str = ""     # for kind == "text": a chunk of assistant output
    tool: str = ""     # for kind == "tool": tool name
    arg: str = ""      # compact human-meaningful tool argument (path/command)


@dataclass
class AgentResult:
    ok: bool
    text: str = ""        # final assistant message (verdicts are parsed from this)
    error: str = ""
    retryable: bool = False  # transient infra failure: retry without burning attempts


OnEvent = Callable[[AgentEvent], None]


class Runner:
    """Base adapter. Subclasses set `name`/`binary` and override `_command`
    and `_parse_line` for their CLI's streaming output format."""

    name = "base"
    binary = ""
    # Minimum spacing between process launches. Some backends fail when many
    # sessions boot at once; adapters raise this where they know better.
    spawn_spacing_s = 0.0

    _spawn_lock = threading.Lock()
    _last_spawn = 0.0

    def __init__(self, extra_args: Optional[List[str]] = None):
        self.extra_args = list(extra_args or [])

    # -- capabilities ------------------------------------------------------- #
    def available(self) -> bool:
        return bool(self.binary) and shutil.which(self.binary) is not None

    def list_models(self) -> List[str]:
        """Exact model slugs this runner accepts. Empty list means 'unknown';
        the resolver then passes user input through verbatim."""
        return []

    # -- execution ------------------------------------------------------------ #
    def _command(self, prompt: str, model: str, readonly: bool) -> List[str]:
        raise NotImplementedError

    def _parse_line(self, line: str, on_event: OnEvent) -> Optional[str]:
        """Consume one stdout line; emit events; return final-result text when
        the line carries it (else None)."""
        on_event(AgentEvent(kind="text", text=line + "\n"))
        return None

    def _gate_spawn(self) -> None:
        cls = type(self)
        if cls.spawn_spacing_s <= 0:
            return
        with Runner._spawn_lock:
            delta = time.monotonic() - Runner._last_spawn
            if delta < cls.spawn_spacing_s:
                time.sleep(cls.spawn_spacing_s - delta)
            Runner._last_spawn = time.monotonic()

    def run(self, prompt: str, cwd: Path, model: str, on_event: OnEvent,
            readonly: bool = False, timeout_s: int = 3600) -> AgentResult:
        cmd = self._command(prompt, model, readonly)
        self._gate_spawn()
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
        except OSError as err:
            return AgentResult(ok=False, error=f"failed to launch {self.binary}: {err}", retryable=True)

        chunks: List[str] = []
        final: Optional[str] = None

        def _capture(ev: AgentEvent) -> None:
            if ev.kind == "text":
                chunks.append(ev.text)
            on_event(ev)

        deadline = time.monotonic() + timeout_s
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if time.monotonic() > deadline:
                    proc.kill()
                    return AgentResult(ok=False, error=f"timed out after {timeout_s}s", retryable=False)
                out = self._parse_line(line.rstrip("\n"), _capture)
                if out is not None:
                    final = out
        finally:
            stderr = ""
            try:
                stderr = proc.stderr.read() if proc.stderr else ""
            except Exception:
                pass
            proc.wait()

        text = final if final is not None else "".join(chunks)
        if proc.returncode != 0:
            tail = (stderr or text)[-2000:]
            retryable = _looks_transient(tail)
            return AgentResult(ok=False, text=text, error=f"{self.binary} exited {proc.returncode}: {tail}",
                               retryable=retryable)
        return AgentResult(ok=True, text=text)


_TRANSIENT_MARKERS = (
    "econnrefused", "etimedout", "enotfound", "socket hang up", "timeout",
    "connection refused", "connection reset", "temporarily unavailable",
    "rate limit", "overloaded", "529", "503", "502",
)


def _looks_transient(text: str) -> bool:
    t = text.lower()
    return any(m in t for m in _TRANSIENT_MARKERS)
