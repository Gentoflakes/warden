"""Project configuration: `.warden/config.json` in the target repo.

Everything project-specific lives here so the engine stays generic:
which runner to use, default models, the project's own rule documents
(injected into every worker prompt), worktree location, dashboard port.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from . import WardenError

CONFIG_DIR = ".warden"
CONFIG_FILE = "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "runner": "auto",           # auto | claude | codex | cursor | opencode | mock
    "default_model": "",        # resolved fuzzily against the runner's model list
    "audit_model": "",          # cheaper/faster model for read-only audits
    "audit_runner": "",         # defaults to `runner`
    "rules_files": [],          # repo-relative docs every worker must read first
    "worktree_root": "",        # defaults to ~/.warden/worktrees/<project>
    "dashboard_port": 8999,
    "spawn_spacing_s": 2.0,     # min seconds between agent process launches
    "model_aliases": {},        # user shorthand -> exact slug, checked first
    "runner_args": {},          # extra CLI args per runner, e.g. {"claude": ["--allowedTools", "..."]}
}


def find_project_root(start: Path | None = None) -> Path:
    """The nearest ancestor containing .git (the repo warden operates on)."""
    cur = (start or Path.cwd()).resolve()
    for p in [cur, *cur.parents]:
        if (p / ".git").exists():
            return p
    raise WardenError(
        f"No git repository found at or above {cur}. "
        "Warden isolates each unit in a git worktree, so it needs a repo."
    )


@dataclass
class Config:
    project_root: Path
    data: Dict[str, Any] = field(default_factory=dict)

    @property
    def warden_dir(self) -> Path:
        return self.project_root / CONFIG_DIR

    @property
    def logs_dir(self) -> Path:
        return self.warden_dir / "logs"

    @property
    def worktree_root(self) -> Path:
        configured = self.data.get("worktree_root", "")
        if configured:
            return Path(configured).expanduser()
        # Outside the repo by default: in-repo worktrees confuse recursive
        # tooling and inherit gitignore surprises (hard-won lesson).
        return Path.home() / ".warden" / "worktrees" / self.project_root.name

    def get(self, key: str, default: Any = None) -> Any:
        if key in self.data:
            return self.data[key]
        if default is not None:
            return default
        return DEFAULT_CONFIG.get(key)

    @classmethod
    def load(cls, project_root: Path | None = None) -> "Config":
        root = project_root or find_project_root()
        path = root / CONFIG_DIR / CONFIG_FILE
        data: Dict[str, Any] = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as err:
                raise WardenError(f"Invalid JSON in {path}: {err}") from err
        return cls(project_root=root, data={**DEFAULT_CONFIG, **data})

    def save(self) -> Path:
        path = self.warden_dir / CONFIG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
        return path
