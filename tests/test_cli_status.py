import json
from pathlib import Path

from warden.cli import main


def test_status_json_reports_each_manifest_unit(tmp_path, capsys, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    manifest_path = root / "wave.manifest.json"
    manifest_path.write_text(json.dumps({
        "name": "release",
        "base_branch": "main",
        "max_parallel": 3,
        "units": [
            {"id": "build", "goal": "Build release"},
            {"id": "deploy", "goal": "Deploy release", "depends_on": ["build"]},
        ],
    }), encoding="utf-8")
    Path(f"{manifest_path}.state.json").write_text(json.dumps({
        "units": {
            "build": {"status": "succeeded", "attempts": 1, "audit": "pass"},
            "deploy": {"status": "running", "attempts": 2},
        },
    }), encoding="utf-8")
    monkeypatch.chdir(root)

    assert main(["status", "--manifest", str(manifest_path), "--json"]) == 0

    assert json.loads(capsys.readouterr().out) == {
        "wave": "release",
        "base_branch": "main",
        "max_parallel": 3,
        "units": [
            {
                "id": "build",
                "status": "succeeded",
                "depends_on": [],
                "attempts": 1,
                "audit": "pass",
            },
            {
                "id": "deploy",
                "status": "running",
                "depends_on": ["build"],
                "attempts": 2,
            },
        ],
    }
