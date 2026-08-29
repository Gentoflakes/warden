"""End-to-end wave in a temp git repo with the deterministic mock runner.

Exercises the full lifecycle: worktree isolation, dependency ordering,
touches conflict serialization, verify-gate failure + retry, audit rejection
+ retry, blocked cascade, resumability, and the event stream.
"""
import json
import subprocess
import threading
from pathlib import Path

import pytest

from warden.config import Config
from warden.engine import Engine
from warden.manifest import Manifest
from warden.runners import get_runner
from warden.state import State, state_path_for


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


def make_engine(root, tmp_path, units, **mkw):
    cfg = Config(project_root=root, data={
        "runner": "mock",
        "worktree_root": str(tmp_path / "wt"),
    })
    cfg.warden_dir.mkdir(parents=True, exist_ok=True)
    raw = {"name": "testwave", "base_branch": "main", "default_model": "mock-smart",
           "audit_model": "mock-fast", "max_parallel": 2, "units": units, **mkw}
    mpath = cfg.warden_dir / "testwave.manifest.json"
    mpath.write_text(json.dumps(raw), encoding="utf-8")
    manifest = Manifest.load(mpath)
    state = State(state_path_for(mpath))
    return Engine(manifest, state, cfg, get_runner("mock"), quiet=True), cfg, mpath


def _check_cmd(rel, needle):
    return (f"python -c \"import pathlib,sys; "
            f"sys.exit(0 if '{needle}' in pathlib.Path('{rel}').read_text() else 1)\"")


def test_happy_path_with_dependency(repo, tmp_path):
    units = [
        {"id": "a", "touches": ["out/a.txt"],
         "verify": [_check_cmd("out/a.txt", "A done")],
         "goal": "Do A. MOCK:write=out/a.txt=A done"},
        {"id": "b", "depends_on": ["a"], "touches": ["out/b.txt"],
         "verify": [_check_cmd("out/b.txt", "B done")],
         "goal": "Do B after A. MOCK:write=out/b.txt=B done"},
    ]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 0
    st = json.loads(state_path_for(mpath).read_text())
    assert st["units"]["a"]["status"] == "succeeded"
    assert st["units"]["b"]["status"] == "succeeded"
    assert st["units"]["a"]["audit"] == "pass"
    # b started after a finished (dependency respected)
    assert st["units"]["b"]["started_at"] >= st["units"]["a"]["finished_at"]
    # branches exist in the main repo
    branches = _git(["branch", "--list", "warden/testwave/*"], repo).stdout
    assert "warden/testwave/a" in branches and "warden/testwave/b" in branches
    # events stream recorded verdicts
    events = [json.loads(l) for l in
              (cfg.logs_dir / "testwave.events.jsonl").read_text().splitlines()]
    assert any(e["event"] == "audit_verdict" and e["verdict"] == "pass" for e in events)


def test_verify_failure_retries_and_recovers(repo, tmp_path):
    units = [{
        "id": "flaky", "touches": ["out/f.txt"], "max_attempts": 2,
        "verify": [_check_cmd("out/f.txt", "fixed")],
        "goal": "Do flaky. MOCK:write=out/f.txt=fixed MOCK:fail_verify_once",
    }]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 0
    st = json.loads(state_path_for(mpath).read_text())
    assert st["units"]["flaky"]["status"] == "succeeded"
    assert st["units"]["flaky"]["attempts"] == 2
    events = [json.loads(l) for l in
              (cfg.logs_dir / "testwave.events.jsonl").read_text().splitlines()]
    outcomes = [e["outcome"] for e in events if e["event"] == "verify_finished"]
    assert outcomes.count("fail") >= 1 and outcomes[-1] == "pass"


def test_audit_rejection_feeds_back_then_passes(repo, tmp_path):
    units = [{
        "id": "aud", "touches": ["out/g.txt"], "max_attempts": 2,
        "verify": [],
        "goal": "Do audited work. MOCK:write=out/g.txt=ok MOCK:audit_fail_once",
    }]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 0
    events = [json.loads(l) for l in
              (cfg.logs_dir / "testwave.events.jsonl").read_text().splitlines()]
    verdicts = [e["verdict"] for e in events if e["event"] == "audit_verdict"]
    assert verdicts == ["fail", "pass"]


def test_failed_dependency_blocks_dependents(repo, tmp_path):
    units = [
        {"id": "bad", "touches": ["out/x.txt"], "max_attempts": 1,
         "verify": ["python -c \"import sys; sys.exit(1)\""],
         "goal": "Always fails verify. MOCK:write=out/x.txt=whatever"},
        {"id": "child", "depends_on": ["bad"], "touches": ["out/y.txt"],
         "verify": [], "goal": "Never runs. MOCK:write=out/y.txt=nope"},
    ]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 2
    st = json.loads(state_path_for(mpath).read_text())
    assert st["units"]["bad"]["status"] == "failed"
    assert st["units"]["child"]["status"] == "blocked"


def test_resume_skips_green_units(repo, tmp_path):
    units = [
        {"id": "a", "touches": ["out/a.txt"], "verify": [],
         "goal": "Do A. MOCK:write=out/a.txt=A done"},
    ]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 0
    first = json.loads(state_path_for(mpath).read_text())["units"]["a"]["finished_at"]
    # Re-run: unit already succeeded, engine must not re-execute it.
    manifest = Manifest.load(mpath)
    state = State(state_path_for(mpath))
    engine2 = Engine(manifest, state, cfg, get_runner("mock"), quiet=True)
    assert engine2.run() == 0
    second = json.loads(state_path_for(mpath).read_text())["units"]["a"]["finished_at"]
    assert first == second


def test_resume_restarts_unit_left_running_by_stopped_orchestrator(repo, tmp_path):
    units = [
        {"id": "done", "mode": "explore", "goal": "Already completed."},
        {"id": "orphan", "mode": "explore", "goal": "Resume this unit."},
    ]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    engine.state.set("done", status="succeeded", finished_at=123.0)
    engine.state.set("orphan", status="running", attempts=1)

    resumed = threading.Thread(target=engine.run, daemon=True)
    resumed.start()
    resumed.join(timeout=2)
    was_stuck = resumed.is_alive()
    if was_stuck:
        engine.state.set("orphan", status="pending")
        resumed.join(timeout=10)

    assert not was_stuck, "a stale running state must not hang the resumed wave"
    state = json.loads(state_path_for(mpath).read_text())["units"]
    assert state["done"]["finished_at"] == 123.0
    assert state["orphan"]["status"] == "succeeded"
    assert state["orphan"]["attempts"] == 2


def test_dependent_unit_receives_dependency_output(repo, tmp_path):
    """A dependent unit's worktree must contain its dependency's committed
    output (live-found: a CLI unit forked from main could not import the
    library its sibling had just built)."""
    units = [
        {"id": "lib", "touches": ["out/lib.txt"], "verify": [],
         "goal": "Build the lib. MOCK:write=out/lib.txt=lib code"},
        {"id": "app", "depends_on": ["lib"], "touches": ["out/app.txt"],
         # The gate proves the dependency's file is PRESENT in app's worktree.
         "verify": [_check_cmd("out/lib.txt", "lib code"),
                    _check_cmd("out/app.txt", "app done")],
         "goal": "Build the app on top of the lib. MOCK:write=out/app.txt=app done"},
    ]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 0
    st = json.loads(state_path_for(mpath).read_text())["units"]
    assert st["app"]["status"] == "succeeded"
    # The audit fork point of app is AFTER the dependency merge: the lib
    # commit must be reachable from it.
    app_wt = st["app"]["worktree"]
    log_at_base = subprocess.run(
        ["git", "log", "--format=%s", st["app"]["base_commit"]],
        cwd=app_wt, capture_output=True, text=True).stdout
    assert "mock(lib)" in log_at_base


def test_touches_conflict_serializes(repo, tmp_path):
    units = [
        {"id": "u1", "touches": ["out/shared.txt"], "verify": [],
         "goal": "Write shared. MOCK:write=out/shared.txt=one"},
        {"id": "u2", "touches": ["out/shared.txt"], "verify": [],
         "goal": "Write shared too. MOCK:write=out/shared.txt=two"},
    ]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    assert engine.run() == 0
    st = json.loads(state_path_for(mpath).read_text())["units"]
    # They must not overlap in time despite max_parallel=2.
    s1, f1 = st["u1"]["started_at"], st["u1"]["finished_at"]
    s2, f2 = st["u2"]["started_at"], st["u2"]["finished_at"]
    assert f1 <= s2 or f2 <= s1
