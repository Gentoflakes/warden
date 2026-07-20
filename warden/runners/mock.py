"""Deterministic mock runner: try Warden end-to-end with zero API keys.

It behaves like a tiny, obedient coding agent driven by directives embedded
in the unit goal:

    MOCK:write=<relpath>=<content>   write a file and commit it
    MOCK:fail_verify_once            first attempt writes broken output, the
                                     retry (with gate feedback) fixes it
    MOCK:audit_fail_once             first audit returns AUDIT: FAIL, the
                                     re-audit passes

With no directives, an edit unit writes mock_output/<unit_id>.txt. Audit
prompts always get a verdict. Used by `warden demo` and the test suite to
exercise the full lifecycle: worktrees, scheduling, verify gates, audit
gates, retries, events, dashboard.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import List, Optional

from .base import AgentEvent, AgentResult, OnEvent, Runner

_UNIT_RE = re.compile(r"=== YOUR UNIT: (\S+) ===")
_AUDIT_UNIT_RE = re.compile(r"=== UNIT UNDER AUDIT: (\S+) ===")
# Content runs to end of line but stops before a following MOCK: directive,
# so one goal line can carry several writes.
_WRITE_RE = re.compile(r"MOCK:write=([^=\s]+)=((?:(?!MOCK:)[^\n])*)")


def _git(args: List[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=warden-mock", "-c", "user.email=mock@warden.local", *args],
        cwd=str(cwd), capture_output=True, text=True,
    )


class MockRunner(Runner):
    name = "mock"
    binary = ""

    def available(self) -> bool:
        return True

    def list_models(self) -> List[str]:
        return ["mock-fast", "mock-smart"]

    def run(self, prompt: str, cwd: Path, model: str, on_event: OnEvent,
            readonly: bool = False, timeout_s: int = 3600,
            extra_env: Optional[dict] = None) -> AgentResult:
        # Visible on the dashboard timeline; WARDEN_MOCK_DELAY_S stretches it
        # so screencasts and live demos have watchable pacing.
        time.sleep(float(os.environ.get("WARDEN_MOCK_DELAY_S", "0.4")))
        if _AUDIT_UNIT_RE.search(prompt):
            return self._audit(prompt, cwd, on_event)
        if readonly or "READ-ONLY EXPLORATION" in prompt:
            on_event(AgentEvent(kind="tool", tool="read", arg="(mock exploration)"))
            return AgentResult(ok=True, text="Mock exploration: inventory complete. No defects found.")
        return self._edit(prompt, cwd, on_event, extra_env or {})

    # -- worker ---------------------------------------------------------------- #
    def _edit(self, prompt: str, cwd: Path, on_event: OnEvent,
              extra_env: dict) -> AgentResult:
        m = _UNIT_RE.search(prompt)
        unit_id = m.group(1) if m else "unit"
        writes = [(p, c) for p, c in _WRITE_RE.findall(prompt)]
        if not writes:
            writes = [(f"mock_output/{unit_id}.txt", f"mock work for {unit_id}")]

        # An obedient agent honoring the steering contract: read the inbox at
        # a safe point, apply MOCK:write directives found in pending messages,
        # and acknowledge every message in the ack file.
        steered = self._apply_steering(extra_env, writes, on_event)

        fail_once = "MOCK:fail_verify_once" in prompt
        marker = cwd / ".mock_state" / f"{unit_id}.failed_once"
        is_retry = "did not pass its verification/audit gate" in prompt
        sabotage = fail_once and not marker.exists() and not is_retry

        for rel, content in writes:
            path = cwd / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            body = "SABOTAGED" if sabotage else content
            path.write_text(body + "\n", encoding="utf-8")
            on_event(AgentEvent(kind="tool", tool="write", arg=rel))
            _git(["add", rel], cwd)
        if sabotage:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
            # Keep the marker out of `git status`: digest treats untracked
            # files as risk (work not on the branch), and the mock's own
            # bookkeeping must not look like forgotten agent work.
            common = _git(["rev-parse", "--git-common-dir"], cwd).stdout.strip()
            if common:
                exc = (cwd / common).resolve() / "info" / "exclude"
                exc.parent.mkdir(parents=True, exist_ok=True)
                if ".mock_state/" not in (exc.read_text(encoding="utf-8") if exc.exists() else ""):
                    with exc.open("a", encoding="utf-8") as f:
                        f.write(".mock_state/\n")

        res = _git(["commit", "-m", f"mock({unit_id}): {'broken first draft' if sabotage else 'implement goal'}"], cwd)
        combined = res.stdout + res.stderr
        nothing_staged = "nothing to commit" in combined or "nothing added to commit" in combined
        if res.returncode != 0 and not nothing_staged:
            return AgentResult(ok=False, error=f"mock commit failed: {combined.strip()[:400]}")
        text = (f"Mock worker finished unit {unit_id}: wrote {len(writes)} file(s) and committed."
                + (" (intentionally broken first draft)" if sabotage else "")
                + (f" Applied operator steering: {steered}." if steered else ""))
        on_event(AgentEvent(kind="text", text=text))
        return AgentResult(ok=True, text=text)

    @staticmethod
    def _apply_steering(extra_env: dict, writes: list, on_event: OnEvent) -> str:
        inbox = extra_env.get("WARDEN_STEERING_INBOX", "")
        ack = extra_env.get("WARDEN_STEERING_ACK", "")
        if not inbox or not Path(inbox).exists():
            return ""
        pending = re.findall(r"^\[(s\d+)\]\s*(.*)$",
                             Path(inbox).read_text(encoding="utf-8", errors="replace"),
                             re.MULTILINE)
        if not pending:
            return ""
        acked = []
        for mid, msg in pending:
            for rel, content in _WRITE_RE.findall(msg):
                writes.append((rel, content))
            on_event(AgentEvent(kind="tool", tool="steering", arg=f"[{mid}] {msg[:80]}"))
            acked.append(f"[{mid}] applied: {msg[:100]}")
        with Path(ack).open("a", encoding="utf-8") as f:
            f.write("\n".join(acked) + "\n")
        return ", ".join(mid for mid, _ in pending)

    # -- auditor -------------------------------------------------------------- #
    def _audit(self, prompt: str, cwd: Path, on_event: OnEvent) -> AgentResult:
        m = _AUDIT_UNIT_RE.search(prompt)
        unit_id = m.group(1) if m else "unit"
        on_event(AgentEvent(kind="tool", tool="git diff", arg="(mock audit)"))
        if "MOCK:audit_fail_once" in prompt:
            marker = cwd / ".mock_state" / f"{unit_id}.audit_failed_once"
            if not marker.exists():
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("1", encoding="utf-8")
                return AgentResult(ok=True, text=(
                    "Reviewed the diff against the fork point.\n"
                    "AUDIT: FAIL\n"
                    f"- mock finding: {unit_id} committed a placeholder that does not satisfy the goal."
                ))
        return AgentResult(ok=True, text=(
            "Reviewed the diff against the fork point. Scope respected, nothing weakened.\n"
            "AUDIT: PASS"
        ))
