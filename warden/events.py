"""Structured event stream: one append-only JSONL file per run.

This is the observability backbone the dashboard renders. Field names follow
the OpenTelemetry GenAI vocabulary (agent/tool/attempt) so a later OTLP
export is a mapping, not a rewrite. Records decisions and structures only -
never prompt or response contents.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()

# Keys whose values give a human a compact answer to "what is this agent
# touching right now" (a path, command, or pattern).
TOOL_ARG_KEYS = (
    "path", "file_path", "target_file", "command",
    "pattern", "glob_pattern", "globPattern", "query", "url", "search_term",
)


class EventLog:
    def __init__(self, logs_dir: Path, run: str):
        self.path = logs_dir / f"{run}.events.jsonl"
        self.run = run

    def emit(self, **payload: Any) -> None:
        payload.setdefault("ts", time.time())
        payload["run"] = self.run
        try:
            line = json.dumps(payload, ensure_ascii=False, default=str)
            with _LOCK:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except Exception:
            pass  # observability must never break orchestration


def compact_tool_arg(inp: Any) -> str:
    if isinstance(inp, dict):
        for k in TOOL_ARG_KEYS:
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()[:200]
        for v in inp.values():
            if isinstance(v, str) and v.strip():
                return v.strip()[:200]
    elif isinstance(inp, str):
        return inp.strip()[:200]
    return ""
