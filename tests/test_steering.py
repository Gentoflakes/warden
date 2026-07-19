"""Mid-run steering: ledger lifecycle, boundary injection, inbox pickup,
hold/release, and the Claude Code hook."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from warden.config import Config
from warden.engine import Engine
from warden.manifest import Manifest
from warden.runners import get_runner
from warden.state import State, state_path_for
from warden.steering import SteeringChannel

HOOK = Path(__file__).parents[1] / "integrations" / "claude" / "warden_steering_hook.py"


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


def make_engine(root, tmp_path, units):
    cfg = Config(project_root=root, data={
        "runner": "mock", "worktree_root": str(tmp_path / "wt"),
    })
    cfg.warden_dir.mkdir(parents=True, exist_ok=True)
    raw = {"name": "steerwave", "base_branch": "main", "default_model": "mock-smart",
           "audit_model": "mock-fast", "max_parallel": 2, "units": units}
    mpath = cfg.warden_dir / "steerwave.manifest.json"
    mpath.write_text(json.dumps(raw), encoding="utf-8")
    manifest = Manifest.load(mpath)
    state = State(state_path_for(mpath))
    return Engine(manifest, state, cfg, get_runner("mock"), quiet=True), cfg, mpath


def read_events(cfg):
    path = cfg.logs_dir / "steerwave.events.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines()]


# ---- channel unit tests ---------------------------------------------------- #

def test_ledger_lifecycle(tmp_path):
    ch = SteeringChannel(tmp_path, "wave")
    mid = ch.send("u1", "prefer the v2 API")
    assert mid == "s1"
    assert [m["id"] for m in ch.undelivered("u1")] == ["s1"]
    inbox = ch.inbox_path("u1").read_text()
    assert "[s1] prefer the v2 API" in inbox

    ch.mark_delivered("u1", ["s1"])
    assert ch.undelivered("u1") == []
    # delivered but unacked stays in the agent-facing inbox
    assert [m["id"] for m in ch.pending("u1")] == ["s1"]
    assert "[s1]" in ch.inbox_path("u1").read_text()

    ch.ack_path("u1").write_text("[s1] applied: switched to v2\n", encoding="utf-8")
    assert ch.reconcile_acks("u1") == ["s1"]
    assert ch.pending("u1") == []
    assert "[s1]" not in ch.inbox_path("u1").read_text()
    msg = ch.messages("u1")[0]
    assert msg["status"] == "acked" and "switched to v2" in msg["ack"]
    # reconcile is idempotent
    assert ch.reconcile_acks("u1") == []


def test_hold_release(tmp_path):
    ch = SteeringChannel(tmp_path, "wave")
    assert not ch.is_held("u1")
    ch.hold("u1", "checking something")
    assert ch.is_held("u1")
    ch.release("u1")
    assert not ch.is_held("u1")
    ch.release("u1")  # releasing twice must not raise


def test_ack_for_unknown_id_ignored(tmp_path):
    ch = SteeringChannel(tmp_path, "wave")
    ch.send("u1", "do the thing")
    ch.ack_path("u1").write_text("[s99] applied: bogus\n", encoding="utf-8")
    assert ch.reconcile_acks("u1") == []
    assert [m["id"] for m in ch.pending("u1")] == ["s1"]


def test_prompt_block_names_ids_and_ack_path(tmp_path):
    ch = SteeringChannel(tmp_path, "wave")
    ch.send("u1", "skip the retry helper")
    block = ch.prompt_block("u1", ch.undelivered("u1"))
    assert "OPERATOR STEERING" in block
    assert "[s1] skip the retry helper" in block
    assert str(ch.ack_path("u1")) in block


# ---- engine integration ----------------------------------------------------- #

def test_steering_sent_before_start_is_injected_and_acked(repo, tmp_path):
    """Boundary injection: a message waiting when the attempt starts lands in
    the prompt, the (mock) agent applies it and acks it, the engine folds the
    ack into the ledger and event stream."""
    units = [{"id": "u1", "touches": ["out/a.txt", "out/steered.txt"], "verify": [],
              "goal": "Do A. MOCK:write=out/a.txt=A done"}]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    engine.steer.send("u1", "also MOCK:write=out/steered.txt=steered content")
    assert engine.run() == 0

    st = json.loads(state_path_for(mpath).read_text())["units"]["u1"]
    assert st["status"] == "succeeded"
    steered = Path(st["worktree"]) / "out" / "steered.txt"
    assert steered.exists() and "steered content" in steered.read_text()

    msgs = engine.steer.messages("u1")
    assert msgs[0]["status"] == "acked"
    events = read_events(cfg)
    assert any(e["event"] == "steering_delivered" and e["id"] == "s1" for e in events)
    assert any(e["event"] == "steering_acked" and e["id"] == "s1" for e in events)


def test_steering_mid_run_picked_up_from_inbox(repo, tmp_path, monkeypatch):
    """Inbox pickup: a message sent while the agent is mid-attempt is applied
    without any restart (the mock agent polls the inbox at its safe point,
    exactly as the prompt contract instructs real agents to)."""
    monkeypatch.setenv("WARDEN_MOCK_DELAY_S", "2.0")
    units = [{"id": "u1", "touches": ["out/a.txt", "out/mid.txt"], "verify": [],
              "goal": "Do A. MOCK:write=out/a.txt=A done"}]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)

    t = threading.Thread(target=engine.run)
    t.start()
    deadline = time.time() + 20
    while time.time() < deadline:
        if engine.state.status("u1") == "running":
            break
        time.sleep(0.05)
    assert engine.state.status("u1") == "running"
    engine.steer.send("u1", "urgent: MOCK:write=out/mid.txt=course corrected")
    t.join(timeout=60)
    assert not t.is_alive()

    st = json.loads(state_path_for(mpath).read_text())["units"]["u1"]
    assert st["status"] == "succeeded"
    assert st["attempts"] == 1, "steering must not need a retry to be applied"
    mid = Path(st["worktree"]) / "out" / "mid.txt"
    assert mid.exists() and "course corrected" in mid.read_text()
    assert engine.steer.messages("u1")[0]["status"] == "acked"


def test_hold_delays_start_until_release(repo, tmp_path):
    units = [{"id": "u1", "touches": ["out/a.txt"], "verify": [],
              "goal": "Do A. MOCK:write=out/a.txt=A done"}]
    engine, cfg, mpath = make_engine(repo, tmp_path, units)
    engine.steer.hold("u1")

    t = threading.Thread(target=engine.run)
    t.start()
    time.sleep(2.5)
    assert engine.state.status("u1") == "pending", "held unit must not start"
    engine.steer.release("u1")
    t.join(timeout=60)
    assert not t.is_alive()
    assert engine.state.status("u1") == "succeeded"


# ---- Claude Code hook -------------------------------------------------------- #

def _run_hook(env):
    return subprocess.run([sys.executable, str(HOOK)], input="{}",
                          capture_output=True, text=True, env=env)


def test_claude_hook_injects_once_then_stays_quiet(tmp_path):
    import os
    ch = SteeringChannel(tmp_path, "wave")
    ch.send("u1", "use the shared fixture instead")
    env = {**os.environ,
           "WARDEN_STEERING_INBOX": str(ch.inbox_path("u1")),
           "WARDEN_STEERING_ACK": str(ch.ack_path("u1"))}

    first = _run_hook(env)
    assert first.returncode == 0
    out = json.loads(first.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert "[s1] use the shared fixture instead" in ctx
    assert str(ch.ack_path("u1")) in ctx

    # Same pending message again: already injected, must stay silent.
    second = _run_hook(env)
    assert second.returncode == 0 and second.stdout.strip() == ""

    # A NEW message is injected (and only the new one).
    ch.send("u1", "another instruction")
    third = _run_hook(env)
    ctx3 = json.loads(third.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "[s2] another instruction" in ctx3 and "[s1]" not in ctx3


def test_claude_hook_inert_outside_wave(tmp_path):
    import os
    env = {k: v for k, v in os.environ.items()
           if k not in ("WARDEN_STEERING_INBOX", "WARDEN_STEERING_ACK")}
    res = _run_hook(env)
    assert res.returncode == 0 and res.stdout.strip() == ""
