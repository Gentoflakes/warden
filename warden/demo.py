"""`warden demo`: the 60-second, zero-API-key tour.

Creates a sandbox git repo, writes a 4-unit manifest that exercises the whole
lifecycle (parallel units, a dependency chain, a verify-gate failure with a
retry, an audit rejection with a retry), runs it with the deterministic mock
runner, and opens the live dashboard so you can watch.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from .config import Config
from .engine import Engine
from .manifest import Manifest
from .runners import get_runner
from .state import State, state_path_for


def _git(args, cwd):
    return subprocess.run(
        ["git", "-c", "user.name=warden-demo", "-c", "user.email=demo@warden.local", *args],
        cwd=str(cwd), capture_output=True, text=True,
    )


DEMO_MANIFEST = {
    "name": "demo-wave",
    "base_branch": "main",
    "default_model": "mock-smart",
    "audit_model": "mock-fast",
    "max_parallel": 2,
    "publish": "none",
    "units": [
        {
            "id": "feature_alpha",
            "mode": "edit",
            "touches": ["mock_output/alpha.txt"],
            "verify": ["python -c \"import pathlib,sys; sys.exit(0 if 'alpha ready' in pathlib.Path('mock_output/alpha.txt').read_text() else 1)\""],
            "goal": "Implement feature alpha. MOCK:write=mock_output/alpha.txt=alpha ready",
        },
        {
            "id": "feature_beta_flaky",
            "mode": "edit",
            "touches": ["mock_output/beta.txt"],
            "verify": ["python -c \"import pathlib,sys; sys.exit(0 if 'beta ready' in pathlib.Path('mock_output/beta.txt').read_text() else 1)\""],
            "goal": ("Implement feature beta. The first draft ships broken so you can watch "
                     "the verify gate catch it and feed the failure back. "
                     "MOCK:write=mock_output/beta.txt=beta ready MOCK:fail_verify_once"),
        },
        {
            "id": "feature_gamma_audited",
            "mode": "edit",
            "touches": ["mock_output/gamma.txt"],
            "verify": [],
            "goal": ("Implement feature gamma. The independent auditor rejects the first "
                     "attempt so you can watch the audit gate in action. "
                     "MOCK:write=mock_output/gamma.txt=gamma ready MOCK:audit_fail_once"),
        },
        {
            "id": "integration_summary",
            "mode": "edit",
            "depends_on": ["feature_alpha", "feature_beta_flaky", "feature_gamma_audited"],
            "touches": ["mock_output/summary.txt"],
            "verify": ["python -c \"import pathlib,sys; sys.exit(0 if pathlib.Path('mock_output/summary.txt').exists() else 1)\""],
            "goal": ("Write the integration summary once every feature unit has landed. "
                     "MOCK:write=mock_output/summary.txt=all features integrated"),
        },
    ],
}


def run_demo(open_dashboard: bool = True, port: int = 8999) -> int:
    root = Path(tempfile.mkdtemp(prefix="warden-demo-"))
    print(f"Demo sandbox: {root}")
    _git(["init", "-b", "main"], root)
    (root / "README.md").write_text("# Warden demo sandbox\n", encoding="utf-8")
    _git(["add", "."], root)
    _git(["commit", "-m", "init"], root)

    cfg = Config(project_root=root, data={
        "runner": "mock",
        "worktree_root": str(root / ".warden-worktrees"),
        "dashboard_port": port,
    })
    cfg.warden_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = cfg.warden_dir / "demo-wave.manifest.json"
    manifest_path.write_text(json.dumps(DEMO_MANIFEST, indent=2), encoding="utf-8")

    manifest = Manifest.load(manifest_path)
    state = State(state_path_for(manifest_path))
    runner = get_runner("mock")

    if open_dashboard:
        from .dashboard import ensure_running
        ensure_running(cfg.warden_dir, root, port)
        print(f"Dashboard: http://localhost:{port}  (keep it open; the wave starts now)")

    engine = Engine(manifest, state, cfg, runner)
    code = engine.run()
    print()
    print(engine.status_report())
    print()
    print("What just happened:")
    print("  - 3 feature units ran as isolated agents in their own git worktrees")
    print("  - feature_beta_flaky shipped a broken draft; the verify gate caught it")
    print("    and the retry carried the failure evidence back to the worker")
    print("  - feature_gamma_audited was rejected by the independent auditor first,")
    print("    then passed on the fixed attempt")
    print("  - integration_summary waited for all three, then landed")
    print(f"  - every branch is inspectable: git -C {root} branch --list 'warden/*'")
    print(f"  - the full event stream: {cfg.logs_dir / 'demo-wave.events.jsonl'}")
    return code
