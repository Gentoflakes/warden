"""Resumable per-unit state, persisted next to the manifest.

Re-running a wave picks up where it left off: succeeded units are skipped,
failed units can be reset individually, workers resume into their existing
worktrees so committed partial work survives restarts and kills.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict

PENDING = "pending"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
BLOCKED = "blocked"  # a dependency failed, so this unit can never run
TERMINAL = {SUCCEEDED, FAILED, BLOCKED}


class State:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.data: Dict[str, Any] = {"units": {}}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                # A corrupt state file must not silently restart a wave from
                # scratch; fail loudly so the operator decides.
                raise
        self.data.setdefault("units", {})

    def unit(self, uid: str) -> Dict[str, Any]:
        return self.data["units"].setdefault(uid, {"status": PENDING, "attempts": 0})

    def set(self, uid: str, **kw: Any) -> None:
        with self._lock:
            self.unit(uid).update(kw)
            self._flush()

    def status(self, uid: str) -> str:
        return self.unit(uid).get("status", PENDING)

    def reset(self, uid: str | None = None) -> None:
        with self._lock:
            if uid:
                self.data["units"][uid] = {"status": PENDING, "attempts": 0}
            else:
                self.data["units"] = {}
            self._flush()

    def mark_stopped_running(self) -> int:
        """After a killed orchestrator, running units are lies. Patch them to
        failed so dashboards don't show phantom running units (hard-won rule:
        killing orchestrators leaves lies behind)."""
        n = 0
        with self._lock:
            for uid, st in self.data["units"].items():
                if st.get("status") == RUNNING:
                    st["status"] = FAILED
                    st["error"] = "orchestrator stopped while unit was running"
                    st["finished_at"] = time.time()
                    n += 1
            self._flush()
        return n

    def _flush(self) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        # On Windows, os.replace fails with EACCES while a reader (the
        # dashboard polls this file) has it open. Retry briefly; readers hold
        # it for milliseconds. Without this, observing a wave could kill it.
        for attempt in range(20):
            try:
                tmp.replace(self.path)
                return
            except PermissionError:
                time.sleep(0.02 * (attempt + 1))
        tmp.replace(self.path)


def state_path_for(manifest_path: Path) -> Path:
    return manifest_path.with_suffix(manifest_path.suffix + ".state.json")
