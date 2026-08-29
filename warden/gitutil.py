"""Git helpers + worktree lifecycle. One branch + one worktree per edit unit."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List

from . import WardenError


def run_git(args: List[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "--no-pager", *args], cwd=str(cwd), capture_output=True, text=True
    )


def branch_name(run: str, unit_id: str) -> str:
    return f"warden/{run}/{unit_id}"


def worktree_dir(worktree_root: Path, run: str, unit_id: str) -> Path:
    return worktree_root / f"{run}__{unit_id}"


def ensure_worktree(repo: Path, worktree_root: Path, run: str, unit_id: str,
                    base_ref: str) -> tuple[Path, str]:
    """Create (or resume into) the unit's worktree. Returns (path, fork_commit).

    Idempotent: an existing worktree/branch is reused so a relaunched wave
    continues from committed partial work instead of losing it.
    """
    wt = worktree_dir(worktree_root, run, unit_id)
    branch = branch_name(run, unit_id)
    if wt.exists():
        fork = run_git(["merge-base", branch, base_ref], repo).stdout.strip() or \
            run_git(["rev-parse", "HEAD"], wt).stdout.strip()
        return wt, fork
    # A worktree deleted from disk stays registered in git and blocks
    # `worktree add` with "missing but already registered"; prune first.
    run_git(["worktree", "prune"], repo)
    wt.parent.mkdir(parents=True, exist_ok=True)
    exists = run_git(["rev-parse", "--verify", branch], repo).returncode == 0
    args = ["worktree", "add"]
    if exists:
        args += [str(wt), branch]
    else:
        args += ["-b", branch, str(wt), base_ref]
    res = run_git(args, repo)
    if res.returncode != 0:
        raise WardenError(f"git worktree add failed for {unit_id}: {res.stderr.strip()}")
    if exists:
        # Reusing a surviving branch (resume): the branch tip may already
        # carry unit commits, so the audit fork point is the merge-base with
        # the wave base, never the tip (a tip fork point makes the audit diff
        # empty and blinds the auditor).
        fork = run_git(["merge-base", branch, base_ref], repo).stdout.strip() or \
            run_git(["rev-parse", "HEAD"], wt).stdout.strip()
    else:
        fork = run_git(["rev-parse", "HEAD"], wt).stdout.strip()
    return wt, fork


def merge_branch(wt: Path, branch: str) -> tuple[bool, str]:
    """Merge `branch` into the worktree's checked-out branch (used to bring a
    dependency's output into a dependent unit before its worker starts).
    Idempotent: already-merged branches are a no-op. On conflict the merge is
    aborted and (False, reason) returned."""
    if run_git(["rev-parse", "--verify", branch], wt).returncode != 0:
        return True, f"{branch} does not exist (explore dep or no commits); skipped"
    res = run_git(["-c", "user.name=warden", "-c", "user.email=warden@local",
                   "merge", "--no-edit", branch,
                   "-m", f"warden: merge dependency {branch}"], wt)
    if res.returncode != 0:
        reason = (res.stdout + res.stderr).strip()[:800]
        run_git(["merge", "--abort"], wt)
        return False, reason
    return True, ""


def remove_worktrees(repo: Path, worktree_root: Path, run: str, unit_ids: List[str]) -> List[str]:
    removed = []
    for uid in unit_ids:
        wt = worktree_dir(worktree_root, run, uid)
        if wt.exists():
            run_git(["worktree", "remove", "--force", str(wt)], repo)
            removed.append(str(wt))
    run_git(["worktree", "prune"], repo)
    return removed


def current_branch(repo: Path) -> str:
    return run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo).stdout.strip()
