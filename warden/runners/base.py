"""The Runner contract every adapter implements."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional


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
    # Deliver the prompt on stdin instead of as an argv element. Prompts
    # carry multi-KB rule blocks; argv has hard length limits on Windows
    # (~32k chars for CreateProcess, less through cmd.exe shims) and
    # oversized argv silently truncates or hangs some CLIs.
    prompt_via_stdin = True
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

    def _resolve_argv(self, cmd: List[str]) -> List[str]:
        """Make argv launchable on every platform. Windows package managers
        install CLIs as .cmd/.bat/.ps1 shims which CreateProcess cannot start
        directly (WinError 2), so wrap them in their interpreter."""
        resolved = shutil.which(cmd[0])
        if not resolved:
            return cmd
        low = resolved.lower()
        if low.endswith((".cmd", ".bat")):
            return ["cmd.exe", "/d", "/c", resolved, *cmd[1:]]
        if low.endswith(".ps1"):
            return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", resolved, *cmd[1:]]
        return [resolved, *cmd[1:]]

    def run(self, prompt: str, cwd: Path, model: str, on_event: OnEvent,
            readonly: bool = False, timeout_s: int = 3600,
            extra_env: Optional[Dict[str, str]] = None) -> AgentResult:
        argv_prompt = "" if self.prompt_via_stdin else prompt
        cmd = self._resolve_argv(self._command(argv_prompt, model, readonly))
        if not self.prompt_via_stdin:
            cmd = [c for c in cmd if c != ""]
        # extra_env carries per-unit channel paths (e.g. the steering inbox)
        # into the agent process, where runner-native hooks can read them.
        env = {**os.environ, **extra_env} if extra_env else None
        self._gate_spawn()
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), env=env,
                stdin=subprocess.PIPE if self.prompt_via_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
        except OSError as err:
            return AgentResult(ok=False, error=f"failed to launch {self.binary}: {err}", retryable=True)

        if self.prompt_via_stdin and proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except OSError:
                pass  # child exited early; its stderr will explain

        chunks: List[str] = []
        final: Optional[str] = None

        def _capture(ev: AgentEvent) -> None:
            if ev.kind == "text":
                chunks.append(ev.text)
            on_event(ev)

        # Drain stderr concurrently: a child that fills the stderr pipe while
        # we block reading stdout deadlocks both processes.
        stderr_chunks: List[str] = []

        def _drain_stderr() -> None:
            try:
                for ln in proc.stderr or []:
                    stderr_chunks.append(ln)
            except Exception:
                pass

        drain = threading.Thread(target=_drain_stderr, daemon=True)
        drain.start()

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
            proc.wait()
            drain.join(timeout=5)
            stderr = "".join(stderr_chunks)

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
