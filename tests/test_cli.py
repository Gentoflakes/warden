import json

from warden.cli import main


def test_status_json_reports_every_manifest_unit(tmp_path, monkeypatch, capsys):
    root = tmp_path / "project"
    warden_dir = root / ".warden"
    warden_dir.mkdir(parents=True)
    (root / ".git").mkdir()
    manifest = warden_dir / "release.manifest.json"
    manifest.write_text(json.dumps({
        "name": "release",
        "units": [
            {"id": "build", "goal": "Build the release artifact."},
            {"id": "deploy", "goal": "Deploy the release artifact."},
        ],
    }), encoding="utf-8")
    manifest.with_suffix(".json.state.json").write_text(json.dumps({
        "units": {
            "build": {"status": "succeeded", "attempts": 1},
            "deploy": {"status": "running", "attempts": 2},
        },
    }), encoding="utf-8")
    monkeypatch.chdir(root)

    assert main(["status", "--manifest", "release", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report == {
        "name": "release",
        "units": [
            {"id": "build", "status": "succeeded", "attempts": 1},
            {"id": "deploy", "status": "running", "attempts": 2},
        ],
    }
