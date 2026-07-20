"""`warden digest` (evidence-ranked morning queue) and `warden integrate`
(stepwise verified merge train) against real waves run with the mock runner.

The failure modes under test are the documented ones: risk must follow the
EVIDENCE trail (audit rejections, gate failures, attempts), textual conflicts
between parallel branches must be predicted without a checkout, and the
train must catch the semantic case git cannot see: two branches that are
green alone and broken together.
"""
import json
import subprocess

import pytest

from warden import WardenError
from warden.config import Config
from warden.digest import BAND_DEEP, BAND_READY, build_digest, run_integration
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


def _check_cmd(rel, needle):
    return (f"python -c \"import pathlib,sys; "
            f"sys.exit(0 if '{needle}' in pathlib.Path('{rel}').read_text() else 1)\"")


def _absent_cmd(rel):
    return (f"python -c \"import pathlib,sys; "
            f"sys.exit(1 if pathlib.Path('{rel}').exists() else 0)\"")


def _run_wave(root, tmp_path, units, expect=0):
    cfg = Config(project_root=root, data={
        "runner": "mock",
        "worktree_root": str(tmp_path / "wt"),
    })
    cfg.warden_dir.mkdir(parents=True, exist_ok=True)
    raw = {"name": "testwave", "base_branch": "main", "default_model": "mock-smart",
           "audit_model": "mock-fast", "max_parallel": 2, "units": units}
    mpath = cfg.warden_dir / "testwave.manifest.json"
    mpath.write_text(json.dumps(raw), encoding="utf-8")
    manifest = Manifest.load(mpath)
    state = State(state_path_for(mpath))
    engine = Engine(manifest, state, cfg, get_runner("mock"), quiet=True)
    assert engine.run() == expect
    return cfg, manifest, State(state_path_for(mpath))


def _merge_tree_supported(repo):
    r = _git(["merge-tree", "--write-tree", "main", "main"], repo)
    return r.returncode == 0


# --------------------------------------------------------------------------- #
# digest
# --------------------------------------------------------------------------- #

def test_digest_ranks_by_evidence(repo, tmp_path):
    units = [
        {"id": "clean", "touches": ["out/a.txt"],
         "verify": [_check_cmd("out/a.txt", "A done")],
         "goal": "Do A. MOCK:write=out/a.txt=A done"},
        {"id": "risky", "touches": ["out/r.txt"], "max_attempts": 3,
         "verify": [_check_cmd("out/r.txt", "fixed")],
         "goal": "Do risky. MOCK:write=out/r.txt=fixed "
                 "MOCK:fail_verify_once MOCK:audit_fail_once"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units)
    d = build_digest(cfg, m, state)

    by_id = {b.unit: b for b in d.branches}
    assert by_id["clean"].mergeable and by_id["risky"].mergeable
    assert by_id["clean"].score == 0 and by_id["clean"].band == BAND_READY
    assert not by_id["clean"].factors

    risky = by_id["risky"]
    assert risky.score > by_id["clean"].score
    assert risky.band == BAND_DEEP
    reasons = " | ".join(f.reason for f in risky.factors)
    assert "audit rejected" in reasons
    assert "gates failed" in reasons
    assert "attempts" in reasons
    assert risky.focus  # evidence comes with reviewer instructions

    # order: independent units, lowest risk first
    assert d.order == ["clean", "risky"]
    md = d.to_markdown()
    assert "merge-ready" in md and "deep review" in md and "Recommended merge order" in md
    json.loads(d.to_json())  # digest is machine-readable


def test_digest_flags_out_of_scope_files(repo, tmp_path):
    # The unit declares out/a.txt but ALSO writes out/rogue.txt.
    units = [
        {"id": "drift", "touches": ["out/a.txt"], "verify": [],
         "goal": "Do A. MOCK:write=out/a.txt=ok MOCK:write=out/rogue.txt=surprise"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units)
    d = build_digest(cfg, m, state)
    b = d.branches[0]
    assert "out/rogue.txt" in b.out_of_scope
    assert any("OUTSIDE declared scope" in f.reason for f in b.factors)


def test_digest_predicts_pairwise_conflicts(repo, tmp_path):
    if not _merge_tree_supported(repo):
        pytest.skip("git too old for merge-tree --write-tree")
    units = [
        {"id": "u1", "touches": ["out/shared.txt"], "verify": [],
         "goal": "Write shared. MOCK:write=out/shared.txt=one"},
        {"id": "u2", "touches": ["out/shared.txt"], "verify": [],
         "goal": "Write shared too. MOCK:write=out/shared.txt=two"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units)
    d = build_digest(cfg, m, state)
    assert len(d.conflicts) == 1
    c = d.conflicts[0]
    assert {c.a, c.b} == {"u1", "u2"} and c.known
    assert "out/shared.txt" in c.files
    assert "CONFLICT" in d.to_markdown()


def test_digest_excludes_failed_units(repo, tmp_path):
    units = [
        {"id": "good", "touches": ["out/a.txt"], "verify": [],
         "goal": "Do A. MOCK:write=out/a.txt=ok"},
        {"id": "bad", "touches": ["out/x.txt"], "max_attempts": 1,
         "verify": ["python -c \"import sys; sys.exit(1)\""],
         "goal": "Always fails. MOCK:write=out/x.txt=whatever"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units, expect=2)
    d = build_digest(cfg, m, state)
    by_id = {b.unit: b for b in d.branches}
    assert by_id["good"].mergeable and not by_id["bad"].mergeable
    assert d.order == ["good"]
    assert "Not mergeable" in d.to_markdown()


# --------------------------------------------------------------------------- #
# integrate
# --------------------------------------------------------------------------- #

def test_integrate_happy_path(repo, tmp_path):
    units = [
        {"id": "a", "touches": ["out/a.txt"],
         "verify": [_check_cmd("out/a.txt", "A done")],
         "goal": "Do A. MOCK:write=out/a.txt=A done"},
        {"id": "b", "touches": ["out/b.txt"],
         "verify": [_check_cmd("out/b.txt", "B done")],
         "goal": "Do B. MOCK:write=out/b.txt=B done"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units)
    report = run_integration(cfg, m, state, quiet=True)
    assert report.ok
    assert all(s.merged and not s.verify_failed for s in report.steps)
    # ONE branch to review, holding both units' work.
    tip = "warden/testwave/integration"
    assert "A done" in _git(["show", f"{tip}:out/a.txt"], repo).stdout
    assert "B done" in _git(["show", f"{tip}:out/b.txt"], repo).stdout
    # base branch untouched
    assert _git(["show", "main:out/a.txt"], repo).returncode != 0
    events = [json.loads(l) for l in
              (cfg.logs_dir / "testwave.events.jsonl").read_text().splitlines()]
    assert any(e["event"] == "integration_finished" and e["ok"] for e in events)


def test_integrate_stops_on_textual_conflict(repo, tmp_path):
    units = [
        {"id": "u1", "touches": ["out/shared.txt"], "verify": [],
         "goal": "Write shared. MOCK:write=out/shared.txt=one"},
        {"id": "u2", "touches": ["out/shared.txt"], "verify": [],
         "goal": "Write shared too. MOCK:write=out/shared.txt=two"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units)
    report = run_integration(cfg, m, state, quiet=True)
    assert not report.ok
    assert report.steps[0].merged
    stop = report.steps[1]
    assert not stop.merged and "out/shared.txt" in stop.conflict_files
    # The train holds exactly the verified first unit; it is still green.
    tip = "warden/testwave/integration"
    assert _git(["show", f"{tip}:out/shared.txt"], repo).returncode == 0


def test_integrate_catches_semantic_break(repo, tmp_path):
    """Both branches are individually green and merge WITHOUT textual
    conflict, but unit 'by' asserts a world where out/x.txt does not exist.
    Only cumulative re-verification on the train can catch that."""
    units = [
        {"id": "ax", "touches": ["out/x.txt"],
         "verify": [_check_cmd("out/x.txt", "X")],
         "goal": "Write X. MOCK:write=out/x.txt=X"},
        {"id": "by", "touches": ["out/y.txt"],
         "verify": [_absent_cmd("out/x.txt")],
         "goal": "Write Y. MOCK:write=out/y.txt=Y"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units)
    report = run_integration(cfg, m, state, quiet=True)
    assert not report.ok
    step = next(s for s in report.steps if s.unit == "by")
    assert step.merged and step.semantic and step.verify_failed
    # Rolled back: the integration branch stays green with 'ax' only.
    tip = "warden/testwave/integration"
    assert _git(["show", f"{tip}:out/x.txt"], repo).returncode == 0
    assert _git(["show", f"{tip}:out/y.txt"], repo).returncode != 0
    assert "semantic" in report.message.lower()


def test_integrate_refuses_unaudited_units(repo, tmp_path):
    units = [
        {"id": "good", "touches": ["out/a.txt"], "verify": [],
         "goal": "Do A. MOCK:write=out/a.txt=ok"},
        {"id": "bad", "touches": ["out/x.txt"], "max_attempts": 1,
         "verify": ["python -c \"import sys; sys.exit(1)\""],
         "goal": "Always fails. MOCK:write=out/x.txt=whatever"},
    ]
    cfg, m, state = _run_wave(repo, tmp_path, units, expect=2)
    with pytest.raises(WardenError, match="unaudited|failed"):
        run_integration(cfg, m, state, order=["good", "bad"], quiet=True)
    # default order (digest) integrates only the green unit
    report = run_integration(cfg, m, state, quiet=True)
    assert report.ok and [s.unit for s in report.steps] == ["good"]
