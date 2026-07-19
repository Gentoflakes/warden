"""Manifest: the contract between the planner and the engine.

A manifest is a JSON file describing a *wave* of work as a DAG of units.
Each unit is a self-contained goal with declared file scope (`touches`),
dependencies, verify commands, and an audit requirement. The linter encodes
lessons from real production waves so manifests fail BEFORE agents burn
tokens on impossible or under-specified goals.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import WardenError

MODES = ("edit", "explore")
PUBLISH_MODES = ("none", "push", "pr")


@dataclass
class Unit:
    id: str
    goal: str
    mode: str = "edit"
    depends_on: List[str] = field(default_factory=list)
    touches: List[str] = field(default_factory=list)
    verify: List[str] = field(default_factory=list)
    model: Optional[str] = None
    max_attempts: int = 2
    base: Optional[str] = None  # fork ref; defaults to manifest base_branch
    audit: bool = True

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Unit":
        return Unit(
            id=d["id"],
            goal=d["goal"],
            mode=d.get("mode", "edit"),
            depends_on=list(d.get("depends_on", [])),
            touches=list(d.get("touches", [])),
            verify=list(d.get("verify", [])),
            model=d.get("model"),
            max_attempts=int(d.get("max_attempts", 2)),
            base=d.get("base"),
            audit=bool(d.get("audit", True)),
        )


@dataclass
class Manifest:
    name: str
    units: List[Unit]
    base_branch: str = "HEAD"
    default_model: str = ""
    audit_model: str = ""
    max_parallel: int = 2
    serialize_touches: bool = True
    publish: str = "none"  # none | push | pr
    pr_base: str = ""

    @staticmethod
    def from_dict(raw: Dict[str, Any], fallback_name: str = "wave") -> "Manifest":
        return Manifest(
            name=raw.get("name", fallback_name),
            units=[Unit.from_dict(u) for u in raw.get("units", [])],
            base_branch=raw.get("base_branch", "HEAD"),
            default_model=raw.get("default_model", ""),
            audit_model=raw.get("audit_model", ""),
            max_parallel=int(raw.get("max_parallel", 2)),
            serialize_touches=bool(raw.get("serialize_touches", True)),
            publish=raw.get("publish", "none"),
            pr_base=raw.get("pr_base", ""),
        )

    @staticmethod
    def load(path: Path) -> "Manifest":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise WardenError(f"Manifest not found: {path}")
        except json.JSONDecodeError as err:
            raise WardenError(f"Manifest is not valid JSON ({path}): {err}")
        return Manifest.from_dict(raw, fallback_name=path.stem.replace(".manifest", ""))

    def unit(self, uid: str) -> Unit:
        for u in self.units:
            if u.id == uid:
                return u
        raise WardenError(f"Unknown unit id: {uid}")


# --------------------------------------------------------------------------- #
# Linter. Each rule exists because its absence cost real hours in production
# waves. E = blocks the run; W = printed loudly, run proceeds.
# --------------------------------------------------------------------------- #

@dataclass
class Finding:
    severity: str  # "E" | "W"
    unit: str      # unit id or "-" for manifest-level
    rule: str
    message: str

    def __str__(self) -> str:
        return f"[{self.severity}] {self.unit}: {self.rule} - {self.message}"


_PATHLIKE = re.compile(r"[\w./\\-]+\.(?:py|ts|tsx|js|jsx|go|rs|java|rb|md|json|yaml|yml|toml|sql|sh|ps1)\b")


def _path_tokens(cmd: str) -> List[str]:
    return [m.group(0).replace("\\", "/") for m in _PATHLIKE.finditer(cmd)]


def lint(m: Manifest) -> List[Finding]:
    out: List[Finding] = []
    ids = [u.id for u in m.units]

    # -- structural errors ------------------------------------------------- #
    seen: set = set()
    for uid in ids:
        if uid in seen:
            out.append(Finding("E", uid, "duplicate-id", "unit id appears more than once"))
        seen.add(uid)

    if m.publish not in PUBLISH_MODES:
        out.append(Finding("E", "-", "bad-publish", f"publish must be one of {PUBLISH_MODES}"))

    for u in m.units:
        if u.mode not in MODES:
            out.append(Finding("E", u.id, "bad-mode", f"mode must be one of {MODES}"))
        for dep in u.depends_on:
            if dep not in seen:
                out.append(Finding("E", u.id, "unknown-dep", f"depends_on references unknown unit '{dep}'"))

    # Cycle detection (iterative DFS).
    graph = {u.id: [d for d in u.depends_on if d in seen] for u in m.units}
    state: Dict[str, int] = {}  # 0 visiting, 1 done

    def has_cycle(start: str) -> bool:
        stack = [(start, iter(graph.get(start, [])))]
        state[start] = 0
        while stack:
            node, it = stack[-1]
            advanced = False
            for nxt in it:
                if state.get(nxt) == 0:
                    return True
                if nxt not in state:
                    state[nxt] = 0
                    stack.append((nxt, iter(graph.get(nxt, []))))
                    advanced = True
                    break
            if not advanced:
                state[node] = 1
                stack.pop()
        return False

    for uid in ids:
        if uid not in state and has_cycle(uid):
            out.append(Finding("E", uid, "dep-cycle", "dependency cycle detected involving this unit"))
            break

    # -- lesson-derived rules ------------------------------------------------ #
    for u in m.units:
        if u.mode != "edit":
            continue
        touch_set = {t.replace("\\", "/") for t in u.touches}

        # LESSON: a unit was told to run a test file that was not in its scope;
        # the worker created it, then failed audit for scope violation. Every
        # path a verify command references must be in `touches`.
        for cmd in u.verify:
            for tok in _path_tokens(cmd):
                if not any(tok.endswith(t) or t.endswith(tok) for t in touch_set):
                    out.append(Finding(
                        "W", u.id, "verify-path-not-in-touches",
                        f"verify references '{tok}' which is not in touches - if the worker "
                        f"must create or edit it, the audit will fail it for scope violation",
                    ))

        # LESSON: units without gates ship unverified work.
        if not u.verify:
            out.append(Finding("W", u.id, "no-verify", "edit unit has no verify commands - nothing gates the result"))

        # LESSON: workers cannot see the coordinator's conversation. A goal
        # without concrete file pointers forces re-discovery or guessing.
        if len(u.goal) < 120:
            out.append(Finding("W", u.id, "thin-goal",
                               "goal is very short; workers start with zero context - include "
                               "defect evidence, exact files, and the required end-state"))
        if not _PATHLIKE.search(u.goal) and not u.touches:
            out.append(Finding("W", u.id, "no-file-pointers",
                               "goal contains no file paths and touches is empty"))

    # LESSON: a catalog-wide gate on a mid-chain unit can only go green after
    # ALL siblings land; it fails a unit that did its own job perfectly.
    # Heuristic: identical verify command on 2+ units that don't depend on
    # each other.
    cmd_owners: Dict[str, List[str]] = {}
    for u in m.units:
        for cmd in u.verify:
            cmd_owners.setdefault(cmd, []).append(u.id)
    for cmd, owners in cmd_owners.items():
        if len(owners) < 2:
            continue
        chained = all(
            any(a in m.unit(b).depends_on or b in m.unit(a).depends_on for b in owners if b != a)
            for a in owners
        )
        if not chained:
            out.append(Finding("W", ",".join(owners), "shared-wide-gate",
                               f"the same verify command gates {len(owners)} units that may run "
                               f"in parallel; wave-wide gates belong on the LAST unit of a chain: {cmd[:80]}"))

    # Touches overlap between units not ordered by deps.
    for i, a in enumerate(m.units):
        for b in m.units[i + 1:]:
            overlap = set(a.touches) & set(b.touches)
            if not overlap:
                continue
            ordered = a.id in b.depends_on or b.id in a.depends_on
            if ordered:
                continue
            if m.serialize_touches:
                out.append(Finding("W", f"{a.id},{b.id}", "touches-overlap",
                                   f"{len(overlap)} shared file(s) will force serialization "
                                   f"(e.g. {sorted(overlap)[0]}); chain them with depends_on/base if one "
                                   f"consumes the other's output, or set serialize_touches:false only "
                                   f"for line-disjoint edits"))
            else:
                out.append(Finding("W", f"{a.id},{b.id}", "parallel-shared-file",
                                   f"serialize_touches is false and these units share {sorted(overlap)[0]} - "
                                   f"tell each unit to touch ONLY its own rows and never reformat shared regions"))

    if m.publish == "pr" and not m.pr_base:
        out.append(Finding("W", "-", "pr-without-base", "publish is 'pr' but pr_base is empty; PRs will target base_branch"))

    return out


def errors(findings: List[Finding]) -> List[Finding]:
    return [f for f in findings if f.severity == "E"]
