import subprocess

import pytest

from warden.gitutil import ensure_worktree, merge_branch


def _git(args, cwd):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t.t", *args],
        cwd=str(cwd), capture_output=True, text=True,
    )


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _git(["init", "-b", "main"], root)
    (root / "README.md").write_text("x\n")
    _git(["add", "."], root)
    _git(["commit", "-m", "init"], root)
    return root


def test_fresh_worktree_forks_at_base(repo, tmp_path):
    wt, fork = ensure_worktree(repo, tmp_path / "wt", "w1", "u1", "main")
    assert wt.exists()
    main_head = _git(["rev-parse", "main"], repo).stdout.strip()
    assert fork == main_head


def test_resume_after_worktree_dir_deleted_keeps_merge_base_fork(repo, tmp_path):
    """A surviving branch with unit commits must fork-point at the merge-base,
    not at its own tip, or the audit diff is empty (live-found bug)."""
    import shutil

    wt, fork0 = ensure_worktree(repo, tmp_path / "wt", "w1", "u1", "main")
    (wt / "work.txt").write_text("unit work\n")
    _git(["add", "."], wt)
    _git(["commit", "-m", "unit commit"], wt)
    branch_tip = _git(["rev-parse", "HEAD"], wt).stdout.strip()

    shutil.rmtree(wt)  # simulate a crashed/cleaned machine, branch survives

    wt2, fork = ensure_worktree(repo, tmp_path / "wt", "w1", "u1", "main")
    assert wt2.exists()
    main_head = _git(["rev-parse", "main"], repo).stdout.strip()
    assert fork == main_head != branch_tip
    # committed work survived the resume
    assert (wt2 / "work.txt").exists()


def test_resume_into_existing_worktree_is_idempotent(repo, tmp_path):
    wt, fork0 = ensure_worktree(repo, tmp_path / "wt", "w1", "u1", "main")
    wt2, fork1 = ensure_worktree(repo, tmp_path / "wt", "w1", "u1", "main")
    assert wt == wt2 and fork0 == fork1


def test_conflicting_merge_restores_clean_worktree(repo, tmp_path):
    wt, _ = ensure_worktree(repo, tmp_path / "wt", "w1", "dependent", "main")

    (repo / "README.md").write_text("dependency\n")
    _git(["add", "README.md"], repo)
    _git(["commit", "-m", "dependency change"], repo)

    (wt / "README.md").write_text("dependent\n")
    _git(["add", "README.md"], wt)
    _git(["commit", "-m", "dependent change"], wt)
    dependent_head = _git(["rev-parse", "HEAD"], wt).stdout.strip()

    ok, message = merge_branch(wt, "main")

    assert not ok
    assert "CONFLICT" in message
    merge_head = _git(["rev-parse", "--git-path", "MERGE_HEAD"], wt).stdout.strip()
    assert not (wt / merge_head).exists()
    assert _git(["diff", "--diff-filter=U", "--quiet"], wt).returncode == 0
    assert _git(["rev-parse", "HEAD"], wt).stdout.strip() == dependent_head
    assert (wt / "README.md").read_text() == "dependent\n"
