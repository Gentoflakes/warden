"""`warden verify`: standalone branch audit in a clean-room worktree."""
import subprocess

import pytest

from warden import WardenError
from warden.config import Config
from warden.runners import get_runner
from warden.verify import verify_branch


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
    # An "agent branch" with one commit.
    _git(["checkout", "-b", "agent/feature"], root)
    (root / "feature.py").write_text("def feature():\n    return 42\n")
    _git(["add", "."], root)
    _git(["commit", "-m", "Add feature() returning 42"], root)
    _git(["checkout", "main"], root)
    return root


def make_cfg(root):
    cfg = Config(project_root=root, data={"runner": "mock"})
    cfg.warden_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def test_verify_pass_with_gates(repo):
    report = verify_branch(
        make_cfg(repo), get_runner("mock"), "agent/feature",
        checks=["python -c \"import feature; assert feature.feature() == 42\""],
        goal="Add a feature() function returning 42. === UNIT UNDER AUDIT: standalone ===",
        quiet=True)
    assert report.verdict == "PASS"
    assert report.exit_code == 0
    assert len(report.commits) == 1
    assert all(g.ok for g in report.gates)
    # clean room was removed
    assert _git(["worktree", "list"], repo).stdout.count("\n") == 1


def test_verify_failing_gate_sets_exit_1(repo):
    report = verify_branch(
        make_cfg(repo), get_runner("mock"), "agent/feature",
        checks=["python -c \"import sys; sys.exit(1)\""],
        goal="=== UNIT UNDER AUDIT: standalone ===",
        quiet=True)
    assert not report.gates[0].ok
    assert report.exit_code == 1


def test_verify_audit_fail_verdict(repo):
    # MOCK:audit_fail_once makes the mock auditor reject on first sight; the
    # clean room is fresh each time, so verify sees exactly one FAIL.
    report = verify_branch(
        make_cfg(repo), get_runner("mock"), "agent/feature",
        goal="MOCK:audit_fail_once === UNIT UNDER AUDIT: standalone ===",
        quiet=True)
    assert report.verdict == "FAIL"
    assert report.exit_code == 1
    assert "mock finding" in report.audit_findings


def test_verify_unknown_branch_raises(repo):
    with pytest.raises(WardenError):
        verify_branch(make_cfg(repo), get_runner("mock"), "no/such/branch", quiet=True)


def test_verify_branch_without_new_commits_raises(repo):
    with pytest.raises(WardenError) as e:
        verify_branch(make_cfg(repo), get_runner("mock"), "main", quiet=True)
    assert "nothing to verify" in str(e.value)


def test_report_serializes(repo):
    report = verify_branch(
        make_cfg(repo), get_runner("mock"), "agent/feature",
        goal="=== UNIT UNDER AUDIT: standalone ===", quiet=True)
    js = report.to_json()
    assert '"verdict": "PASS"' in js
    md = report.to_markdown()
    assert "Warden verify: agent/feature" in md and "PASS" in md
