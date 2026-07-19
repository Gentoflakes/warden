"""Planner: compile a spec and/or tickets into a lintable wave manifest.

The precise handoff between planning and execution:

    /grill-me  ->  /to-spec  ->  /to-tickets            (human-in-the-loop,
       any IDE or CLI agent, Matt Pocock skills)         vendored in skills/)
                     |                |
                     v                v
    warden plan --spec spec.md --tickets .scratch/<slug>/issues
                     |
                     v
    a READ-ONLY compiler agent explores the repo and emits manifest JSON
    (goals with file:line pointers, touches, depends_on from blocking edges,
    verify commands)
                     |
                     v
    warden lint (lesson-derived rules)  ->  human approves  ->  warden run

The compiler agent runs read-only: it may explore the repo to ground touches
and verify commands in reality, but it cannot edit anything. Warden extracts
the JSON, validates it, resolves model names, lints it, and writes the
manifest for human review. Warden never launches a wave the human has not
seen.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Optional

from . import WardenError
from .config import Config
from .manifest import Manifest, lint
from .runners import Runner
from .runners.base import AgentEvent

MANIFEST_SCHEMA_DOC = """\
{
  "name": "<short-wave-slug>",
  "base_branch": "<branch every unit forks from>",
  "default_model": "<model for workers; empty means runner default>",
  "audit_model": "<cheap fast model for read-only audits>",
  "max_parallel": 2,
  "serialize_touches": true,
  "publish": "none | push | pr",
  "pr_base": "<PR target branch when publish is 'pr'>",
  "units": [
    {
      "id": "<snake_case_unit_id>",
      "mode": "edit | explore",
      "depends_on": ["<unit ids this one is blocked by>"],
      "touches": ["<every repo-relative path this unit may create or edit>"],
      "verify": ["<shell commands that must exit 0, run in the unit worktree>"],
      "max_attempts": 2,
      "goal": "<self-contained goal: defect evidence, exact file:line pointers, required end-state, explicit NO-TOUCH notes for sibling-owned files>"
    }
  ]
}"""

COMPILER_RULES = """\
You are a wave-planning compiler. Convert the spec/tickets below into a Warden
manifest (JSON) describing a DAG of work units for autonomous coding agents.

You are READ-ONLY: explore the repository to ground every unit in reality,
but do not edit, create, or delete anything.

Authoring rules (each one exists because violating it broke a real wave):
 1. Goals must be SELF-CONTAINED. Workers cannot see this conversation, the
    spec, or each other. Every goal carries its own defect evidence, exact
    file:line pointers, and the required end-state.
 2. `touches` must be complete and honest: EVERY path the unit may create or
    edit, including test files its verify commands run. A verify command that
    references a file outside `touches` will fail the unit at audit time.
 3. `depends_on` only for REAL semantic dependencies (one unit consumes
    another's output or API) and for deletion sweeps that must follow
    replacements. Do not chain units merely because they touch different rows
    of the same registry file.
 4. Verify gates must be unit-scoped: a unit's verify may only assert what
    that unit owns or can affect. Wave-wide gates (full test suite, catalog
    checks) belong ONLY on the last unit of the chain.
 5. Prefer vertical slices: each unit should produce something demoable or
    verifiable on its own.
 6. Before writing a "fix/drain all X" goal, actually enumerate X in the repo
    and list the instances in the goal. Never write a goal against a guessed
    inventory.
 7. Units that might discover their root cause lives outside their scope must
    be told explicitly: STOP and report instead of editing out-of-scope files.

Manifest JSON schema:
""" + MANIFEST_SCHEMA_DOC + """

OUTPUT FORMAT: your FINAL message must contain exactly one fenced code block
labeled json containing ONLY the manifest. No other fenced json blocks. Do
NOT use plan/todo tools and do NOT write any file: the fenced JSON block in
your final message is the only deliverable that counts.
"""

_JSON_BLOCK = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


def _read_tickets(tickets_dir: Path) -> str:
    files = sorted(tickets_dir.glob("*.md"))
    if not files:
        raise WardenError(f"No ticket files (*.md) found in {tickets_dir}")
    parts = []
    for f in files:
        parts.append(f"--- ticket file: {f.name} ---\n{f.read_text(encoding='utf-8', errors='replace')}")
    return "\n\n".join(parts)


def build_compiler_prompt(spec_text: str, tickets_text: str, extra: str = "") -> str:
    sources = []
    if spec_text:
        sources.append(f"=== SPEC ===\n{spec_text}")
    if tickets_text:
        sources.append(f"=== TICKETS (blocking edges become depends_on) ===\n{tickets_text}")
    if extra:
        sources.append(f"=== ADDITIONAL INSTRUCTIONS ===\n{extra}")
    if not sources:
        raise WardenError("Nothing to plan from: pass --spec and/or --tickets (or a prompt).")
    return COMPILER_RULES + "\n\n" + "\n\n".join(sources)


def extract_manifest_json(text: str) -> dict:
    blocks = _JSON_BLOCK.findall(text)
    candidates = []
    for b in blocks:
        try:
            obj = json.loads(b)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "units" in obj:
            candidates.append(obj)
    if not candidates:
        # Last resort: the whole message might be bare JSON.
        try:
            obj = json.loads(text.strip())
            if isinstance(obj, dict) and "units" in obj:
                candidates.append(obj)
        except json.JSONDecodeError:
            pass
    if not candidates:
        raise WardenError(
            "The compiler agent's output contained no valid manifest JSON block. "
            "Re-run `warden plan`, or inspect the agent output in .warden/logs/plan.log."
        )
    return candidates[-1]


def _normalize_text(obj):
    """Plain-ASCII punctuation in generated manifests: em/en dashes and arrow
    glyphs die on cp1252 consoles and in some CLI arg paths."""
    if isinstance(obj, str):
        return (obj.replace("\u2014", "-").replace("\u2013", "-")
                .replace("\u2192", "->").replace("\u2018", "'")
                .replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"'))
    if isinstance(obj, list):
        return [_normalize_text(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _normalize_text(v) for k, v in obj.items()}
    return obj


def compile_plan(cfg: Config, runner: Runner, model: str,
                 spec: Optional[Path], tickets: Optional[Path],
                 extra_prompt: str = "", name: str = "") -> Path:
    spec_text = spec.read_text(encoding="utf-8", errors="replace") if spec else ""
    tickets_text = _read_tickets(tickets) if tickets else ""
    prompt = build_compiler_prompt(spec_text, tickets_text, extra_prompt)

    log_path = cfg.logs_dir / "plan.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def on_event(ev: AgentEvent) -> None:
        with log_path.open("a", encoding="utf-8", errors="replace") as lf:
            if ev.kind == "text":
                lf.write(ev.text)
            else:
                lf.write(f"\n[tool: {ev.tool}{' ' + ev.arg if ev.arg else ''}]\n")

    print(f"Planning with {runner.name}"
          + (f" ({model})" if model else "") + " (read-only compiler)...", flush=True)
    # readonly=False on purpose: strict plan modes on several runners hijack
    # the final message into a plan artifact or block the shell, breaking the
    # JSON-output contract. Read-only behavior is enforced by the prompt,
    # exactly as for the auditor.
    result = runner.run(prompt=prompt, cwd=cfg.project_root, model=model,
                        on_event=on_event, readonly=False)
    if not result.ok:
        raise WardenError(f"Compiler agent failed: {result.error[:800]}")

    raw = extract_manifest_json(result.text)
    if name:
        raw["name"] = name
    raw = _normalize_text(raw)
    manifest = Manifest.from_dict(raw)

    out_path = cfg.warden_dir / f"{manifest.name}.manifest.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")

    findings = lint(manifest)
    print(f"\nWrote {out_path}")
    if findings:
        print("Lint findings (fix errors before running; heed warnings):")
        for f in findings:
            print(f"  {f}")
    else:
        print("Lint: clean.")
    print("\nReview the manifest, then launch with:")
    print(f"  warden run --manifest {out_path.name}")
    return out_path
