"""`warden digest` and `warden integrate`: the morning after a wave.

The 2025 DORA data made the problem explicit: AI doubled PR volume and
median review time rose 441 percent, so scarce human review attention is
now the bottleneck of the whole delivery system. A wave that ends with "N
green branches" still dumps that attention problem on a person.

These two commands close the loop:

  digest     rank every branch by EVIDENCE (audit history, gate history,
             attempts, steering, scope drift, structural size), cite the
             evidence next to every point of risk, compute the pairwise
             conflict matrix without checking anything out, and propose a
             dependency-aware merge order. The reviewer spends their budget
             where the evidence says it matters.

  integrate  build the merge train: an integration branch off base, merging
             branches in digest order, re-running the verify commands of
             every unit merged so far after EACH step. Textual conflicts
             stop the train with the conflicting files named; semantic
             breaks (branches that are individually green but fail together,
             the failure mode git cannot see) are caught by the cumulative
             re-verification and rolled back, so the integration branch is
             green at every commit. Warden still never touches the base
             branch: the human merges ONE verified branch instead of N.

Risk scoring is deliberately explainable: every point carries the reason it
was added. A number nobody can interrogate is just vibes with digits.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from subprocess import run as sh_run
from typing import Dict, List, Optional, Tuple

from . import WardenError
from .config import Config
from .events import EventLog
from .gitutil import branch_name, run_git
from .manifest import Manifest
from .state import SUCCEEDED, State

BAND_READY = "merge-ready"
BAND_FOCUS = "focused review"
BAND_DEEP = "deep review"


@dataclass
class Factor:
    points: int
    reason: str


@dataclass
class BranchReport:
    unit: str
    branch: str
    status: str
    mergeable: bool
    score: int = 0
    band: str = BAND_READY
    factors: List[Factor] = field(default_factory=list)
    focus: List[str] = field(default_factory=list)
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0
    out_of_scope: List[str] = field(default_factory=list)
    commits: List[str] = field(default_factory=list)
    attempts: int = 0
    audit: str = ""
    error: str = ""
    depends_on: List[str] = field(default_factory=list)


@dataclass
class Conflict:
    a: str
    b: str
    files: List[str] = field(default_factory=list)
    known: bool = True  # False when git merge-tree is unavailable


@dataclass
class Digest:
    wave: str
    base_branch: str
    generated_at: float
    branches: List[BranchReport] = field(default_factory=list)
    conflicts: List[Conflict] = field(default_factory=list)
    order: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def to_markdown(self) -> str:
        bands = {BAND_READY: 0, BAND_FOCUS: 0, BAND_DEEP: 0}
        mergeable = [b for b in self.branches if b.mergeable]
        for b in mergeable:
            bands[b.band] += 1
        lines = [
            f"# Warden digest: {self.wave}",
            "",
            f"Base `{self.base_branch}`. {len(mergeable)} mergeable branch(es): "
            f"{bands[BAND_READY]} merge-ready, {bands[BAND_FOCUS]} focused review, "
            f"{bands[BAND_DEEP]} deep review.",
            "",
        ]
        if self.order:
            lines.append("## Recommended merge order")
            for i, uid in enumerate(self.order, 1):
                b = next(x for x in self.branches if x.unit == uid)
                lines.append(f"{i}. `{b.branch}` (risk {b.score}, {b.band})")
            lines.append("")
        lines.append("## Branches, riskiest first")
        for b in sorted(mergeable, key=lambda x: -x.score):
            lines += [
                "",
                f"### {b.unit} :: risk {b.score} ({b.band})",
                f"`{b.branch}` | {len(b.commits)} commit(s) | "
                f"{b.files_changed} file(s), +{b.insertions}/-{b.deletions} | "
                f"attempts {b.attempts} | audit {b.audit or 'n/a'}",
            ]
            if b.factors:
                lines.append("Evidence:")
                lines += [f"- +{f.points}: {f.reason}" for f in b.factors]
            else:
                lines.append("Evidence: clean first-attempt pass, no flags.")
            if b.focus:
                lines.append("Reviewer focus:")
                lines += [f"- {f}" for f in b.focus]
        lines += ["", "## Conflict matrix"]
        if not self.conflicts:
            lines.append("No pairwise conflicts between mergeable branches.")
        for c in self.conflicts:
            if c.known:
                lines.append(f"- `{c.a}` x `{c.b}`: CONFLICT"
                             + (f" in {', '.join(c.files)}" if c.files else ""))
            else:
                lines.append(f"- `{c.a}` x `{c.b}`: unknown (git merge-tree unavailable)")
        dead = [b for b in self.branches if not b.mergeable]
        if dead:
            lines += ["", "## Not mergeable"]
            for b in dead:
                lines.append(f"- {b.unit}: {b.status}"
                             + (f" ({b.error[:140]})" if b.error else ""))
        for n in self.notes:
            lines += ["", f"note: {n}"]
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# digest construction
# --------------------------------------------------------------------------- #

def _read_events(cfg: Config, run: str) -> List[dict]:
    path = cfg.logs_dir / f"{run}.events.jsonl"
    if not path.exists():
        return []
    out = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return out


def _in_scope(path: str, touches: List[str]) -> bool:
    p = path.replace("\\", "/")
    for t in touches:
        t = t.replace("\\", "/").rstrip("/")
        if p == t or p.startswith(t + "/") or fnmatch(p, t):
            return True
    return False


def _numstat(repo: Path, base: str, branch: str) -> Tuple[int, int, List[str]]:
    res = run_git(["diff", "--numstat", f"{base}..{branch}"], repo)
    ins = dels = 0
    files: List[str] = []
    for ln in res.stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) != 3:
            continue
        a, d, f = parts
        ins += int(a) if a.isdigit() else 0
        dels += int(d) if d.isdigit() else 0
        files.append(f)
    return ins, dels, files


def _score_unit(b: BranchReport, ev_counts: Dict[str, int], dirty: bool) -> None:
    add = b.factors.append
    if ev_counts.get("audit_fail", 0):
        n = ev_counts["audit_fail"]
        add(Factor(30, f"independent audit rejected {n} attempt(s) before passing"))
        b.focus.append("read the final attempt's diff against the audit findings; "
                       "confirm the rejection was fixed at the root, not routed around")
    if b.attempts > 1:
        add(Factor(min(15 * (b.attempts - 1), 30), f"needed {b.attempts} attempts"))
    if ev_counts.get("verify_fail", 0):
        add(Factor(15, f"deterministic gates failed {ev_counts['verify_fail']} time(s) before passing"))
        b.focus.append("check the last gate failure in the unit log; make sure the fix "
                       "did not narrow the test instead of fixing the code")
    if ev_counts.get("steer", 0):
        n = ev_counts["steer"]
        add(Factor(min(8 * n, 16), f"operator steered mid-run {n} time(s)"))
        b.focus.append("read the steering ledger; confirm each instruction is reflected in the diff")
    if b.out_of_scope:
        add(Factor(25, "changed files OUTSIDE declared scope: " + ", ".join(b.out_of_scope[:6])))
        b.focus.append("out-of-scope files are the first thing to read; nothing in the "
                       "goal justifies them by contract")
    total_lines = b.insertions + b.deletions
    if total_lines > 1200:
        add(Factor(20, f"large diff: {total_lines} changed lines (structural size is the "
                       "strongest predictor of review effort)"))
    elif total_lines > 400:
        add(Factor(10, f"sizeable diff: {total_lines} changed lines"))
    if b.files_changed > 8:
        add(Factor(10, f"wide diff: {b.files_changed} files"))
    if dirty:
        add(Factor(15, "worktree has uncommitted changes (work the branch does not contain)"))
        b.focus.append("uncommitted changes in the worktree never reached the branch; "
                       "inspect the worktree before trusting the diff")
    b.score = min(sum(f.points for f in b.factors), 100)
    b.band = BAND_READY if b.score < 25 else BAND_FOCUS if b.score < 55 else BAND_DEEP


def _merge_tree_conflict(repo: Path, a: str, b: str) -> Optional[Conflict]:
    res = run_git(["merge-tree", "--write-tree", "--name-only", "--no-messages", a, b], repo)
    if res.returncode == 0:
        return None
    if res.returncode == 1:
        files = [ln for ln in res.stdout.splitlines()[1:] if ln.strip()]
        return Conflict(a=a, b=b, files=files)
    # very old git: no --write-tree mode
    return Conflict(a=a, b=b, known=False)


def _topo_order(reports: List[BranchReport]) -> List[str]:
    """Dependency-aware order, ascending risk among peers: foundations first,
    lowest-risk first, so a train failure strands as little as possible."""
    ids = {r.unit for r in reports}
    by_id = {r.unit: r for r in reports}
    indeg = {u: 0 for u in ids}
    for r in reports:
        for d in r.depends_on:
            if d in ids:
                indeg[r.unit] += 1
    order: List[str] = []
    while len(order) < len(ids):
        ready = sorted([u for u in ids if u not in order and indeg[u] == 0],
                       key=lambda u: (by_id[u].score, u))
        if not ready:  # cycle: fall back to risk order (linter should prevent this)
            order += sorted([u for u in ids if u not in order],
                            key=lambda u: (by_id[u].score, u))
            break
        u = ready[0]
        order.append(u)
        for r in reports:
            if u in r.depends_on and r.unit in indeg:
                indeg[r.unit] -= 1
    return order


def build_digest(cfg: Config, m: Manifest, state: State) -> Digest:
    repo = cfg.project_root
    events = _read_events(cfg, m.name)
    d = Digest(wave=m.name, base_branch=m.base_branch, generated_at=time.time())

    for u in m.units:
        if u.mode != "edit":
            continue
        st = state.unit(u.id)
        br = branch_name(m.name, u.id)
        rep = BranchReport(
            unit=u.id, branch=br, status=st.get("status", "pending"),
            mergeable=st.get("status") == SUCCEEDED,
            attempts=int(st.get("attempts", 0)), audit=st.get("audit", ""),
            error=(st.get("error") or "")[:300], depends_on=list(u.depends_on),
        )
        if run_git(["rev-parse", "--verify", br], repo).returncode != 0:
            rep.mergeable = False
            rep.error = rep.error or "branch has no commits"
            d.branches.append(rep)
            continue
        base = st.get("base_commit") or run_git(["merge-base", br, m.base_branch], repo).stdout.strip()
        rep.insertions, rep.deletions, files = _numstat(repo, base, br)
        rep.files_changed = len(files)
        rep.out_of_scope = [f for f in files if u.touches and not _in_scope(f, u.touches)]
        rep.commits = [c for c in run_git(["log", "--format=%h %s", f"{base}..{br}"], repo).stdout.splitlines() if c]
        ev_counts = {
            "audit_fail": sum(1 for e in events if e.get("unit") == u.id
                              and e.get("event") == "audit_verdict" and e.get("verdict") == "fail"),
            "verify_fail": sum(1 for e in events if e.get("unit") == u.id
                               and e.get("event") == "verify_finished" and e.get("outcome") == "fail"),
            "steer": sum(1 for e in events if e.get("unit") == u.id
                         and e.get("event") == "steering_sent"),
        }
        wt = st.get("worktree")
        dirty = bool(wt and Path(wt).exists()
                     and run_git(["status", "--porcelain"], Path(wt)).stdout.strip())
        if rep.mergeable:
            _score_unit(rep, ev_counts, dirty)
        d.branches.append(rep)

    mergeable = [r for r in d.branches if r.mergeable]
    for i, a in enumerate(mergeable):
        for b in mergeable[i + 1:]:
            c = _merge_tree_conflict(repo, a.branch, b.branch)
            if c is not None:
                c.a, c.b = a.unit, b.unit
                d.conflicts.append(c)
                if c.known:
                    for r in (a, b):
                        r.focus.append(f"textual conflict with '{b.unit if r is a else a.unit}': "
                                       "whoever merges second resolves it")
    if any(not c.known for c in d.conflicts):
        d.notes.append("this git version lacks `merge-tree --write-tree`; conflict "
                       "prediction was skipped (git >= 2.38 enables it)")
    d.order = _topo_order(mergeable)
    return d


# --------------------------------------------------------------------------- #
# integration: the verified merge train
# --------------------------------------------------------------------------- #

@dataclass
class Step:
    unit: str
    branch: str
    merged: bool = False
    conflict_files: List[str] = field(default_factory=list)
    verify_failed: str = ""   # first failing command after this merge
    verify_tail: str = ""
    semantic: bool = False    # gates were green on the branch, broke after merge


@dataclass
class IntegrationReport:
    wave: str
    integration_branch: str
    base_branch: str
    ok: bool = False
    steps: List[Step] = field(default_factory=list)
    final_checks: List[dict] = field(default_factory=list)
    message: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def to_markdown(self) -> str:
        lines = [f"# Warden integrate: {self.wave}", "",
                 f"Integration branch `{self.integration_branch}` from `{self.base_branch}`: "
                 + ("**green at every step**" if self.ok else "**stopped early**"), ""]
        for s in self.steps:
            if s.merged and not s.verify_failed:
                lines.append(f"- merged `{s.branch}`; all gates of the train so far re-passed")
            elif not s.merged:
                lines.append(f"- STOP: `{s.branch}` conflicts"
                             + (f" in {', '.join(s.conflict_files)}" if s.conflict_files else ""))
            else:
                kind = "SEMANTIC BREAK" if s.semantic else "gate failure"
                lines.append(f"- STOP ({kind}): after merging `{s.branch}`, "
                             f"`{s.verify_failed}` fails (rolled back; branch stays green)")
                if s.verify_tail:
                    lines.append(f"\n```\n{s.verify_tail[-800:]}\n```")
        for c in self.final_checks:
            lines.append(f"- final check `{c['cmd']}`: {'pass' if c['ok'] else 'FAIL'}")
        if self.message:
            lines += ["", self.message]
        return "\n".join(lines)


def run_integration(cfg: Config, m: Manifest, state: State,
                    checks: Optional[List[str]] = None,
                    order: Optional[List[str]] = None,
                    quiet: bool = False) -> IntegrationReport:
    import tempfile

    repo = cfg.project_root
    digest = build_digest(cfg, m, state)
    order = order or digest.order
    by_id = {u.id: u for u in m.units}
    unknown = [uid for uid in order if uid not in by_id]
    if unknown:
        raise WardenError(f"unknown unit(s) in merge order: {', '.join(unknown)}")
    not_green = [uid for uid in order
                 if not next((b.mergeable for b in digest.branches if b.unit == uid), False)]
    if not_green:
        raise WardenError(
            f"refusing to integrate unaudited/failed unit(s): {', '.join(not_green)}")
    if not order:
        raise WardenError("nothing to integrate: no mergeable branches")

    ibranch = f"warden/{m.name}/integration"
    report = IntegrationReport(wave=m.name, integration_branch=ibranch,
                               base_branch=m.base_branch)
    events = EventLog(cfg.logs_dir, m.name)
    events.emit(event="integration_started", order=order, branch=ibranch)

    def say(msg: str) -> None:
        if not quiet:
            print(msg, flush=True)

    wt = Path(tempfile.mkdtemp(prefix="warden-integrate-")) / "train"
    run_git(["worktree", "prune"], repo)
    res = run_git(["worktree", "add", "-B", ibranch, str(wt), m.base_branch], repo)
    if res.returncode != 0:
        raise WardenError(f"could not create integration worktree: {res.stderr.strip()[:400]}")

    def verify_all(upto: List[str]) -> Tuple[str, str]:
        """Re-run the verify commands of EVERY unit merged so far. This is the
        semantic-conflict net: git cannot see two branches that are green
        alone and broken together, but the union of their gates can."""
        for uid in upto:
            for cmd in by_id[uid].verify:
                r = sh_run(cmd, cwd=str(wt), shell=True, capture_output=True, text=True)
                if r.returncode != 0:
                    return cmd, (r.stdout + r.stderr)[-2000:]
        return "", ""

    try:
        merged: List[str] = []
        for uid in order:
            br = branch_name(m.name, uid)
            step = Step(unit=uid, branch=br)
            report.steps.append(step)
            say(f"[TRAIN    ] merge {br}")
            res = run_git(["-c", "user.name=warden", "-c", "user.email=warden@local",
                           "merge", "--no-ff", "--no-edit", br,
                           "-m", f"warden: integrate {uid}"], wt)
            if res.returncode != 0:
                step.conflict_files = [
                    f for f in run_git(["diff", "--name-only", "--diff-filter=U"], wt).stdout.splitlines() if f]
                run_git(["merge", "--abort"], wt)
                events.emit(event="integration_step", unit=uid, outcome="conflict",
                            files=step.conflict_files[:10])
                report.message = (
                    f"Stopped at '{uid}': textual conflict. The integration branch holds "
                    f"{len(merged)} verified merge(s); resolve the conflict on top of it "
                    f"or re-order with --order.")
                say(f"[STOP     ] {uid}: conflict in {', '.join(step.conflict_files) or '(unknown files)'}")
                return report
            step.merged = True
            cmd, tail = verify_all(merged + [uid])
            if cmd:
                step.verify_failed, step.verify_tail = cmd, tail
                step.semantic = True
                run_git(["reset", "--hard", "HEAD~1"], wt)
                events.emit(event="integration_step", unit=uid, outcome="semantic_break", check=cmd)
                report.message = (
                    f"Stopped at '{uid}': its branch is green alone, but after merging it "
                    f"the train's gates fail ({cmd}). This is a semantic conflict git "
                    f"cannot see. The merge was rolled back; the integration branch "
                    f"stays green with {len(merged)} unit(s).")
                say(f"[STOP     ] {uid}: semantic break ({cmd}); rolled back")
                return report
            merged.append(uid)
            events.emit(event="integration_step", unit=uid, outcome="merged")
            say(f"[OK       ] {uid}: merged; {sum(len(by_id[x].verify) for x in merged)} gate(s) re-passed")

        for cmd in checks or []:
            r = sh_run(cmd, cwd=str(wt), shell=True, capture_output=True, text=True)
            report.final_checks.append({"cmd": cmd, "ok": r.returncode == 0,
                                        "tail": "" if r.returncode == 0 else (r.stdout + r.stderr)[-1500:]})
        report.ok = all(c["ok"] for c in report.final_checks)
        if report.ok:
            report.message = (
                f"All {len(merged)} branch(es) merged; every unit's gates re-passed after "
                f"every step. Review and merge ONE branch: {ibranch}")
        else:
            bad = next(c for c in report.final_checks if not c["ok"])
            report.message = f"Train assembled but final check failed: {bad['cmd']}. Inspect {ibranch}."
        events.emit(event="integration_finished", ok=report.ok, merged=len(merged))
        return report
    finally:
        run_git(["worktree", "remove", "--force", str(wt)], repo)
        run_git(["worktree", "prune"], repo)
