"""`warden verify`: the audit gate as a standalone command.

Point it at ANY agent-produced branch (Claude Code, Conductor, Emdash, a bare
worktree, a coworker's PR) and get an evidence-backed verdict WITHOUT
adopting manifests or the orchestrator:

    warden verify feature/agent-attempt --check "pytest -q"

What it does, in order:
  1. Fork point: merge-base of the branch and the base ref (default HEAD).
  2. Clean room: a fresh detached worktree at the branch tip. Reported
     results are never trusted; everything is re-derived here.
  3. Deterministic gates: every --check command re-runs in the clean room.
  4. Claim-vs-reality: commit messages are claims. The audit agent diffs
     fork..tip and checks the claims against what actually changed.
  5. Independent audit: a fresh-context agent applies the same fail-closed
     rules waves use (scope, weakened validation, symptom patches,
     interface breaks) and must emit a structural verdict.

Exit codes: 0 verdict PASS, 1 verdict FAIL or a gate failed, 2 the audit
infrastructure itself failed (verdict unknown, never treated as pass).
"""
from __future__ import annotations

import json
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from subprocess import run as sh_run
from typing import List, Optional

from . import WardenError
from .config import Config
from .gitutil import run_git
from .prompts import parse_audit_verdict
from .runners import Runner
from .runners.base import AgentEvent

STANDALONE_AUDIT_RULES = """\
You are an independent read-only AUDITOR for a git branch produced by a
coding agent. You must NOT edit, create, delete, or commit anything. Your job
is to decide whether this branch can be trusted, using only evidence you
derive yourself.

Audit procedure (do all of it):
 1. Claims inventory: run `git log --format='%h %s%n%b' {base}..HEAD`. Treat
    every commit message as a CLAIM, not a fact.
 2. Reality: run `git diff {base}..HEAD` (and `--stat`). Cross-check every
    claim against the diff: files claimed edited actually changed; features
    claimed added actually exist (grep the tree for the symbols); anything
    claimed removed is actually gone. List claims the diff does not support.
 3. Scope: {scope_clause}
 4. Fail-closed: no validation weakened, no errors downgraded to warnings, no
    silent fallbacks introduced, no hardcoded test-specific values.
 5. Symptom patches (automatic FAIL): string/regex matching on user or model
    text to steer decisions; case-specific conditionals inside generic code;
    bolted-on alias/keyword tables; prompt text tuned to one test.
 6. Interfaces: exported symbols edited here that have callers elsewhere in
    the tree must keep compatible signatures (grep the call sites).
 7. Quality: no duplicate logic, no narrating comments, no unrelated churn.

{goal_clause}

Your FINAL message MUST contain a line that is exactly `AUDIT: PASS` or
`AUDIT: FAIL`, followed by your findings. For FAIL, list each defect with
file:line evidence. An unsupported claim in a commit message is a finding;
whether it fails the audit depends on whether the actual change is complete
and safe without it.
"""


@dataclass
class GateResult:
    command: str
    ok: bool
    tail: str = ""


@dataclass
class VerifyReport:
    branch: str
    base_ref: str
    fork_point: str
    commits: List[str] = field(default_factory=list)
    gates: List[GateResult] = field(default_factory=list)
    verdict: str = "INFRA-FAIL"  # PASS | FAIL | INFRA-FAIL
    audit_findings: str = ""
    duration_s: float = 0.0

    @property
    def exit_code(self) -> int:
        if self.verdict == "PASS" and all(g.ok for g in self.gates):
            return 0
        if self.verdict == "INFRA-FAIL":
            return 2
        return 1

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def to_markdown(self) -> str:
        icon = {"PASS": "PASS", "FAIL": "FAIL", "INFRA-FAIL": "UNKNOWN (audit infrastructure failed)"}
        lines = [
            f"# Warden verify: {self.branch}",
            "",
            f"Verdict: **{icon[self.verdict]}**",
            f"Fork point: `{self.fork_point[:12]}` (merge-base with `{self.base_ref}`)",
            f"Commits under audit: {len(self.commits)}",
            "",
        ]
        if self.gates:
            lines.append("## Deterministic gates (re-run in a clean worktree)")
            for g in self.gates:
                lines.append(f"- {'PASS' if g.ok else 'FAIL'}: `{g.command}`")
                if not g.ok and g.tail:
                    lines.append(f"\n```\n{g.tail[-1200:]}\n```")
            lines.append("")
        lines.append("## Independent audit")
        lines.append(self.audit_findings or "(no findings text)")
        return "\n".join(lines)


def verify_branch(cfg: Config, runner: Runner, branch: str,
                  base_ref: str = "", model: str = "",
                  checks: Optional[List[str]] = None,
                  goal: str = "", touches: Optional[List[str]] = None,
                  quiet: bool = False) -> VerifyReport:
    t0 = time.time()
    repo = cfg.project_root
    if run_git(["rev-parse", "--verify", branch], repo).returncode != 0:
        raise WardenError(f"branch '{branch}' does not exist in {repo}")
    base_ref = base_ref or "HEAD"
    fork = run_git(["merge-base", branch, base_ref], repo).stdout.strip()
    if not fork:
        raise WardenError(f"no merge-base between '{branch}' and '{base_ref}'")

    report = VerifyReport(branch=branch, base_ref=base_ref, fork_point=fork)
    report.commits = [
        c for c in run_git(["log", "--format=%h %s", f"{fork}..{branch}"], repo).stdout.splitlines() if c
    ]
    if not report.commits:
        raise WardenError(f"'{branch}' has no commits beyond the fork point {fork[:12]}; nothing to verify")

    def say(msg: str) -> None:
        if not quiet:
            print(msg, flush=True)

    # Clean room: detached worktree at the branch tip, never the agent's own
    # working directory. Reported state is not evidence.
    wt = Path(tempfile.mkdtemp(prefix="warden-verify-"))
    wt_dir = wt / "clean"
    res = run_git(["worktree", "add", "--detach", str(wt_dir), branch], repo)
    if res.returncode != 0:
        raise WardenError(f"could not create clean-room worktree: {res.stderr.strip()}")
    try:
        say(f"Clean room at {wt_dir} ({len(report.commits)} commit(s) since {fork[:12]})")
        for cmd in checks or []:
            say(f"  gate: {cmd}")
            r = sh_run(cmd, cwd=str(wt_dir), shell=True, capture_output=True, text=True)
            report.gates.append(GateResult(
                command=cmd, ok=r.returncode == 0,
                tail="" if r.returncode == 0 else (r.stdout + r.stderr)[-2000:]))
            say(f"        {'pass' if r.returncode == 0 else 'FAIL'}")

        scope_clause = (
            "every file changed in the diff must be inside this declared scope:\n"
            + "\n".join(f"      - {t}" for t in touches)
            if touches else
            "no scope was declared; instead flag changes that look unrelated to "
            "the branch's stated purpose (drive-by refactors, config edits, "
            "formatting churn)."
        )
        goal_clause = (
            f"=== STATED GOAL (audit the work against this) ===\n{goal}"
            if goal else
            "No explicit goal was provided: derive the intended outcome from the "
            "commit claims and audit coherence and safety against that."
        )
        prompt = STANDALONE_AUDIT_RULES.replace("{base}", fork) \
            .replace("{scope_clause}", scope_clause) \
            .replace("{goal_clause}", goal_clause)

        log_path = cfg.logs_dir / f"verify-{branch.replace('/', '_')}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)

        def on_event(ev: AgentEvent) -> None:
            with log_path.open("a", encoding="utf-8", errors="replace") as lf:
                lf.write(ev.text if ev.kind == "text" else f"\n[tool: {ev.tool} {ev.arg}]\n")

        say(f"  audit: {runner.name}" + (f" ({model})" if model else "") + " in a fresh context")
        try:
            result = runner.run(prompt=prompt, cwd=wt_dir, model=model,
                                on_event=on_event, readonly=False)
        except Exception as err:  # noqa: BLE001
            report.audit_findings = f"auditor crashed: {type(err).__name__}: {err}"
            return report
        if not result.ok:
            report.audit_findings = f"auditor could not run: {result.error[:1500]}"
            return report
        report.audit_findings = (result.text or "").strip()
        report.verdict = "PASS" if parse_audit_verdict(report.audit_findings) else "FAIL"
        if "AUDIT:" not in report.audit_findings.upper():
            report.verdict = "INFRA-FAIL"  # no structural verdict at all
        return report
    finally:
        report.duration_s = round(time.time() - t0, 1)
        run_git(["worktree", "remove", "--force", str(wt_dir)], repo)
        run_git(["worktree", "prune"], repo)
