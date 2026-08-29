"""The wave engine: dependency-aware, conflict-safe, resumable, audit-gated.

Lifecycle per edit unit:
    ready (deps green, no touches conflict)
      -> isolate (git worktree on its own branch)
      -> run worker agent with the shared ruleset
      -> verify commands (deterministic gate)
      -> independent audit agent (fresh context, structural verdict)
      -> record state, unblock dependents

Design guarantees carried over from production use:
  * A unit only starts once every depends_on unit succeeded.
  * Two units never run concurrently if their declared `touches` intersect
    (unless the manifest opts into line-disjoint parallelism).
  * Edit units run in dedicated worktrees; the engine never auto-merges back.
  * Re-running `run` resumes from the state file; green units are skipped.
  * Transient infra errors retry with backoff and never burn work attempts.
  * Audit-infrastructure failures are reported as orchestrator problems, not
    fed to workers as code findings.
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from subprocess import run as sh_run
from typing import Any, Dict, Optional

from . import WardenError
from .config import Config
from .events import EventLog
from .gitutil import branch_name, ensure_worktree, merge_branch, run_git
from .manifest import Manifest, Unit
from .models import resolve_or_fail
from .prompts import (FIX_FEEDBACK, build_audit_prompt, build_worker_prompt,
                      parse_audit_verdict)
from .runners import Runner
from .runners.base import AgentEvent
from .state import (BLOCKED, FAILED, PENDING, RUNNING, SUCCEEDED, TERMINAL,
                    State)
from .steering import SteeringChannel

AUDIT_INFRA_PREFIX = "AUDIT_INFRA: "
STARTUP_RETRIES = 3


class Engine:
    def __init__(self, manifest: Manifest, state: State, config: Config,
                 runner: Runner, audit_runner: Optional[Runner] = None,
                 quiet: bool = False):
        self.m = manifest
        self.state = state
        self.cfg = config
        self.runner = runner
        self.audit_runner = audit_runner or runner
        self.quiet = quiet
        self.events = EventLog(config.logs_dir, manifest.name)
        self.steer = SteeringChannel(config.warden_dir, manifest.name)
        self._resolve_models()

    # ---- model resolution (fail-closed, before any agent starts) ---------- #
    def _resolve_models(self) -> None:
        aliases = self.cfg.get("model_aliases") or {}
        worker_models = self.runner.list_models()
        if self.m.default_model:
            self.m.default_model = resolve_or_fail(
                self.m.default_model, worker_models, aliases, "default_model")
        for u in self.m.units:
            if u.model:
                u.model = resolve_or_fail(u.model, worker_models, aliases, f"model for unit '{u.id}'")
        if self.m.audit_model:
            self.m.audit_model = resolve_or_fail(
                self.m.audit_model, self.audit_runner.list_models(), aliases, "audit_model")

    # ---- scheduling helpers ------------------------------------------------ #
    def _deps_ok(self, u: Unit) -> Optional[bool]:
        blocked = pending = False
        for dep in u.depends_on:
            st = self.state.status(dep)
            if st in {FAILED, BLOCKED}:
                blocked = True
            elif st != SUCCEEDED:
                pending = True
        if blocked:
            return False
        if pending:
            return None
        return True

    def _touches_conflict(self, u: Unit, running: Dict[str, Unit]) -> bool:
        if not self.m.serialize_touches:
            return False
        mine = set(u.touches)
        return any(mine & set(o.touches) for o in running.values())

    # ---- one unit (worker thread) ------------------------------------------ #
    def _prepare_cwd(self, u: Unit) -> Path:
        if u.mode == "explore":
            return self.cfg.project_root
        wt, fork = ensure_worktree(
            self.cfg.project_root, self.cfg.worktree_root, self.m.name, u.id,
            u.base or self.m.base_branch,
        )
        # A dependent unit must build ON its dependencies' output, so their
        # branches are merged in before the worker starts (found live: a CLI
        # unit forked from main could not import the library its sibling had
        # just built, and the worker improvised a merge itself).
        merged_deps = False
        if u.depends_on and not u.base:
            for dep in u.depends_on:
                if self.m.unit(dep).mode != "edit":
                    continue
                ok, msg = merge_branch(wt, branch_name(self.m.name, dep))
                if not ok:
                    raise WardenError(
                        f"cannot merge dependency branch of '{dep}' into '{u.id}': {msg}")
                merged_deps = True
        # The audit fork point is frozen at first setup, AFTER dependency
        # merges, so the auditor sees exactly this unit's own diff. Never
        # moved on resume: a moved baseline blinds or over-blames the audit.
        existing = self.state.unit(u.id).get("base_commit")
        if existing:
            fork = existing
        elif merged_deps:
            fork = run_git(["rev-parse", "HEAD"], wt).stdout.strip()
        self.state.set(u.id, base_commit=fork, worktree=str(wt))
        return wt

    def _log_path(self, uid: str, kind: str = "agent") -> Path:
        self.cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        return self.cfg.logs_dir / (f"{uid}.audit.log" if kind == "audit" else f"{uid}.log")

    def _say(self, msg: str) -> None:
        if self.quiet:
            return
        try:
            print(msg, flush=True)
        except UnicodeEncodeError:
            # Windows consoles often use cp1252; agent text may not fit in it.
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            print(msg.encode(enc, errors="replace").decode(enc, errors="replace"), flush=True)

    def _run_unit(self, u: Unit) -> Dict[str, Any]:
        # A worker thread must NEVER let an exception escape: the engine loop
        # records the dict it returns, and anything raised would otherwise
        # take the whole wave down with it.
        try:
            return self._run_unit_inner(u)
        except Exception as err:  # noqa: BLE001
            return {"status": FAILED, "summary": "",
                    "error": f"{type(err).__name__}: {err}"}

    def _run_unit_inner(self, u: Unit) -> Dict[str, Any]:
        try:
            cwd = self._prepare_cwd(u)
        except Exception as err:  # noqa: BLE001
            return {"status": FAILED, "summary": "", "error": f"worktree setup failed: {err}"}
        model = u.model or self.m.default_model
        branch = branch_name(self.m.name, u.id) if u.mode == "edit" else ""
        self.state.set(u.id, branch=branch)
        steerable = u.mode == "edit"
        if steerable:
            self.steer.ensure_inbox(u.id)
        base_prompt = build_worker_prompt(
            goal=u.goal, unit_id=u.id, touches=u.touches, mode=u.mode,
            rules_files=self.cfg.get("rules_files") or [],
            branch=branch, publish=self.m.publish,
            pr_base=self.m.pr_base or self.m.base_branch,
            steering_inbox=str(self.steer.inbox_path(u.id)) if steerable else "",
            steering_ack=str(self.steer.ack_path(u.id)) if steerable else "",
        )
        self.events.emit(event="agent_started", unit=u.id, role="worker",
                         model=model, branch=branch, mode=u.mode, runner=self.runner.name)
        log_path = self._log_path(u.id)
        attempts = int(self.state.unit(u.id).get("attempts", 0))
        feedback = ""
        last_text = ""

        for attempt in range(u.max_attempts):
            self._steering_hold_gate(u)
            attempts += 1
            self.state.set(u.id, attempts=attempts)
            self.events.emit(event="attempt_started", unit=u.id, role="worker", attempt=attempts)
            # CLI sessions are stateless across launches, so a retry carries
            # the ORIGINAL goal plus the gate feedback in one prompt.
            prompt = base_prompt if not feedback else base_prompt + "\n" + FIX_FEEDBACK.format(detail=feedback)
            # Boundary injection: steering that arrived since the last attempt
            # goes straight into this prompt. This is the delivery guarantee;
            # the inbox contract and runner hooks only make it FASTER.
            if steerable:
                undelivered = self.steer.undelivered(u.id)
                if undelivered:
                    prompt += self.steer.prompt_block(u.id, undelivered)
                    self.steer.mark_delivered(u.id, [m["id"] for m in undelivered])
                    for m in undelivered:
                        self.events.emit(event="steering_delivered", unit=u.id,
                                         id=m["id"], attempt=attempts, msg=m["msg"][:200])
            result = self._run_agent_with_startup_retries(u, prompt, cwd, model, log_path, attempts)
            if steerable:
                for mid in self.steer.reconcile_acks(u.id):
                    self.events.emit(event="steering_acked", unit=u.id, id=mid, attempt=attempts)
            last_text = (result.text or "")[:4000]
            if not result.ok:
                self.events.emit(event="attempt_finished", unit=u.id, role="worker",
                                 attempt=attempts, outcome="error")
                return {"status": FAILED, "summary": last_text, "error": result.error[:2000]}

            ok, detail = self._verify(u, cwd)
            self.events.emit(event="verify_finished", unit=u.id, attempt=attempts,
                             outcome="pass" if ok else "fail", detail="" if ok else detail[:400])
            if ok and u.mode == "edit" and u.audit:
                ok, detail = self._run_audit(u, cwd)
                if not ok:
                    if detail.startswith(AUDIT_INFRA_PREFIX):
                        # The auditor itself could not run (model slug, auth,
                        # network). Workers cannot fix orchestrator config; do
                        # not burn their attempts on it.
                        return {"status": FAILED, "summary": last_text,
                                "error": f"audit infrastructure failure: {detail[:1500]}"}
                    detail = f"independent audit failed:\n{detail}"
            self.events.emit(event="attempt_finished", unit=u.id, role="worker",
                             attempt=attempts, outcome="pass" if ok else "gate_failed")
            if ok:
                return {"status": SUCCEEDED, "summary": last_text}
            if attempt + 1 >= u.max_attempts:
                return {"status": FAILED, "summary": last_text, "error": f"gate failed: {detail[:2000]}"}
            feedback = detail
        return {"status": FAILED, "summary": last_text, "error": "exhausted attempts"}

    def _steering_hold_gate(self, u: Unit) -> None:
        """Pause (not kill) at a safe boundary while the operator holds this
        unit. The worktree, branch, and accumulated attempts all survive."""
        if not self.steer.is_held(u.id):
            return
        self.events.emit(event="steering_hold", unit=u.id)
        self._say(f"[HELD     ] {u.id} :: paused by operator (warden steer {u.id} --release)")
        while self.steer.is_held(u.id):
            time.sleep(1.0)
        self.events.emit(event="steering_released", unit=u.id)
        self._say(f"[RESUMED  ] {u.id}")

    def _run_agent_with_startup_retries(self, u: Unit, prompt: str, cwd: Path,
                                        model: str, log_path: Path, attempts: int):
        with log_path.open("a", encoding="utf-8", errors="replace") as lf:
            lf.write(f"\n===== attempt {attempts} @ {time.strftime('%H:%M:%S')} =====\n")

        def on_event(ev: AgentEvent) -> None:
            try:
                with log_path.open("a", encoding="utf-8", errors="replace") as lf:
                    if ev.kind == "text":
                        lf.write(ev.text)
                    else:
                        lf.write(f"\n[tool: {ev.tool}{' ' + ev.arg if ev.arg else ''}]\n")
            except OSError:
                pass
            if ev.kind == "tool":
                self.events.emit(event="tool_call", unit=u.id, role="worker",
                                 attempt=attempts, tool=ev.tool, arg=ev.arg)

        extra_env = None
        if u.mode == "edit":
            # Runner-native hooks (e.g. the shipped Claude Code PreToolUse
            # hook) read these to inject pending steering mid-attempt.
            extra_env = {"WARDEN_STEERING_INBOX": str(self.steer.inbox_path(u.id)),
                         "WARDEN_STEERING_ACK": str(self.steer.ack_path(u.id))}
        for startup_attempt in range(STARTUP_RETRIES):
            result = self.runner.run(prompt=prompt, cwd=cwd, model=model,
                                     on_event=on_event, readonly=(u.mode == "explore"),
                                     extra_env=extra_env)
            if result.ok or not result.retryable or startup_attempt + 1 >= STARTUP_RETRIES:
                return result
            wait = 30 * (startup_attempt + 1)
            self._say(f"[RETRY    ] {u.id}: transient runner error ({result.error[:120]}); "
                      f"retry {startup_attempt + 2}/{STARTUP_RETRIES} in {wait}s")
            time.sleep(wait)
        return result

    # ---- gates ------------------------------------------------------------- #
    def _verify(self, u: Unit, cwd: Path) -> tuple[bool, str]:
        for cmd in u.verify:
            res = sh_run(cmd, cwd=str(cwd), shell=True, capture_output=True, text=True)
            if res.returncode != 0:
                tail = (res.stdout + res.stderr)[-2000:]
                return False, f"`{cmd}` exited {res.returncode}:\n{tail}"
        return True, ""

    def _run_audit(self, u: Unit, cwd: Path) -> tuple[bool, str]:
        base = self.state.unit(u.id).get("base_commit") or self.m.base_branch
        prompt = build_audit_prompt(u.goal, u.id, u.touches, str(base))
        log_path = self._log_path(u.id, "audit")
        audit_model = self.m.audit_model or self.m.default_model

        def on_event(ev: AgentEvent) -> None:
            if ev.kind == "tool":
                self.events.emit(event="tool_call", unit=u.id, role="auditor",
                                 tool=ev.tool, arg=ev.arg)

        self.events.emit(event="agent_started", unit=u.id, role="auditor",
                         model=audit_model, runner=self.audit_runner.name)
        try:
            # readonly=False on purpose: strict read-only modes block the
            # shell on several runners, and the auditor NEEDS git diff/log.
            # Read-only behavior is enforced by the audit prompt (production
            # proven), not by the permission mode.
            result = self.audit_runner.run(prompt=prompt, cwd=cwd, model=audit_model,
                                           on_event=on_event, readonly=False)
        except Exception as err:  # noqa: BLE001
            self.events.emit(event="audit_verdict", unit=u.id, verdict="infra_error")
            return False, f"{AUDIT_INFRA_PREFIX}{type(err).__name__}: {err}"
        text = (result.text or "").strip()
        log_path.write_text(text, encoding="utf-8", errors="replace")
        if not result.ok:
            self.events.emit(event="audit_verdict", unit=u.id, verdict="infra_error")
            return False, f"{AUDIT_INFRA_PREFIX}auditor could not run: {result.error[:1200]}"
        verdict_pass = parse_audit_verdict(text)
        self.state.set(u.id, audit="pass" if verdict_pass else "fail")
        self.events.emit(event="audit_verdict", unit=u.id,
                         verdict="pass" if verdict_pass else "fail")
        return verdict_pass, text[:3000]

    # ---- main loop --------------------------------------------------------- #
    def run(self) -> int:
        self.state.reset_stopped_running()
        pool = ThreadPoolExecutor(max_workers=self.m.max_parallel)
        futures: Dict[str, Future] = {}
        running: Dict[str, Unit] = {}
        held_said: set = set()
        try:
            while True:
                for uid in list(futures):
                    fut = futures[uid]
                    if fut.done():
                        try:
                            out = fut.result()
                        except Exception as err:  # noqa: BLE001
                            out = {"status": FAILED, "summary": "",
                                   "error": f"worker thread crashed: {type(err).__name__}: {err}"}
                        self.state.set(uid, finished_at=time.time(), **out)
                        self.events.emit(event="unit_finished", unit=uid,
                                         status=out["status"], error=(out.get("error") or "")[:400])
                        self._say(f"[{out['status'].upper():9}] {uid}"
                                  + (f" :: {out.get('error')}" if out.get("error") else ""))
                        del futures[uid]
                        running.pop(uid, None)

                for u in self.m.units:
                    if self.state.status(u.id) == PENDING and self._deps_ok(u) is False:
                        self.state.set(u.id, status=BLOCKED, error="dependency failed",
                                       finished_at=time.time())
                        self.events.emit(event="unit_finished", unit=u.id,
                                         status=BLOCKED, error="dependency failed")
                        self._say(f"[BLOCKED  ] {u.id} :: dependency failed")

                # At most ONE new start per tick so concurrent launches never
                # stampede a runner's local backend.
                for u in self.m.units:
                    if len(running) >= self.m.max_parallel:
                        break
                    if self.state.status(u.id) != PENDING or u.id in futures:
                        continue
                    if self._deps_ok(u) is not True:
                        continue
                    if self._touches_conflict(u, running):
                        continue
                    if self.steer.is_held(u.id):
                        if u.id not in held_said:
                            held_said.add(u.id)
                            self._say(f"[HELD     ] {u.id} :: not started; held by operator")
                        continue
                    held_said.discard(u.id)
                    self.state.set(u.id, status=RUNNING, started_at=time.time())
                    running[u.id] = u
                    self.events.emit(event="unit_started", unit=u.id, mode=u.mode,
                                     model=u.model or self.m.default_model,
                                     depends_on=u.depends_on)
                    self._say(f"[RUNNING  ] {u.id} ({u.mode}, model={u.model or self.m.default_model or 'runner default'})")
                    futures[u.id] = pool.submit(self._run_unit, u)
                    break

                if not futures and all(self.state.status(u.id) in TERMINAL for u in self.m.units):
                    break
                time.sleep(0.5)
        finally:
            pool.shutdown(wait=True)
        return 0 if all(self.state.status(u.id) == SUCCEEDED for u in self.m.units) else 2

    # ---- reporting ---------------------------------------------------------- #
    def status_report(self) -> str:
        lines = [f"Wave: {self.m.name}   base={self.m.base_branch}   "
                 f"parallel={self.m.max_parallel}   runner={self.runner.name}"]
        for u in self.m.units:
            s = self.state.unit(u.id)
            line = f"  {s.get('status', PENDING):9} {u.id:24} deps={','.join(u.depends_on) or '-'}"
            if s.get("audit"):
                line += f"  audit={s['audit']}"
            if s.get("error"):
                line += f"  err={s['error'][:70]}"
            lines.append(line)
        return "\n".join(lines)
