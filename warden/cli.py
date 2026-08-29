"""Warden command-line interface."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import WardenError, __version__
from .config import Config, find_project_root
from .manifest import Manifest, errors, lint
from .models import resolve
from .state import State, state_path_for


def _resolve_manifest_path(cfg: Config, ref: str) -> Path:
    p = Path(ref)
    if p.exists():
        return p.resolve()
    candidates = [
        cfg.warden_dir / ref,
        cfg.warden_dir / f"{ref}.manifest.json",
    ]
    for c in candidates:
        if c.exists():
            return c
    raise WardenError(
        f"Manifest '{ref}' not found (looked at {p} and under {cfg.warden_dir})."
    )


def _runner_for(cfg: Config, override: str = "") -> "object":
    from .runners import get_runner
    name = override or cfg.get("runner") or "auto"
    extra = (cfg.get("runner_args") or {}).get(name, [])
    r = get_runner(name, extra_args=extra)
    if not r.available():
        raise WardenError(
            f"Runner '{r.name}' is not available (binary '{r.binary}' not on PATH)."
        )
    return r


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def cmd_init(args) -> int:
    root = find_project_root()
    cfg = Config.load(root)
    from .runners import AUTO_ORDER, RUNNERS
    detected = [n for n in AUTO_ORDER if RUNNERS[n]().available()]
    if args.runner:
        cfg.data["runner"] = args.runner
    elif detected:
        cfg.data["runner"] = detected[0]
    path = cfg.save()
    (cfg.logs_dir).mkdir(parents=True, exist_ok=True)

    gi = root / ".gitignore"
    marker = ".warden/"
    if gi.exists() and marker not in gi.read_text(encoding="utf-8", errors="replace"):
        with gi.open("a", encoding="utf-8") as f:
            f.write(f"\n# warden state/logs\n{marker}\n")

    print(f"Initialized {path}")
    print(f"  runner: {cfg.data['runner']}"
          + (f" (detected: {', '.join(detected)})" if detected else " (no agent CLI detected; 'mock' works without one)"))
    print("Next steps:")
    print("  1. Set default_model / audit_model in .warden/config.json (see `warden models`)")
    print("  2. Point rules_files at your project's engineering practice docs")
    print("  3. `warden plan --spec <spec.md>` or write a manifest by hand, then `warden run`")
    return 0


def cmd_models(args) -> int:
    cfg = Config.load()
    r = _runner_for(cfg, args.runner)
    available = r.list_models()
    if args.query:
        q = " ".join(args.query)
        res = resolve(q, available, cfg.get("model_aliases") or {})
        if res.confident:
            print(res.match)
            return 0
        print(f"Ambiguous or unknown: '{q}'")
        for c in res.candidates:
            print(f"  {c}")
        return 1
    if not available:
        print(f"Runner '{r.name}' cannot enumerate models; pass exact slugs and they "
              f"will be used verbatim.")
        return 0
    print(f"{len(available)} models available via {r.name}:")
    for m in available:
        print(f"  {m}")
    return 0


def cmd_lint(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)
    findings = lint(m)
    if not findings:
        print(f"{path.name}: lint clean ({len(m.units)} units).")
        return 0
    for f in findings:
        print(f)
    return 1 if errors(findings) else 0


def cmd_plan(args) -> int:
    cfg = Config.load()
    from .models import resolve_or_fail
    from .planner import compile_plan
    r = _runner_for(cfg, args.runner)
    model = args.model or cfg.get("default_model") or ""
    if model:
        model = resolve_or_fail(model, r.list_models(), cfg.get("model_aliases") or {}, "plan model")
    compile_plan(
        cfg, r, model,
        spec=Path(args.spec).resolve() if args.spec else None,
        tickets=Path(args.tickets).resolve() if args.tickets else None,
        extra_prompt=args.prompt or "",
        name=args.name or "",
    )
    return 0


def cmd_run(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)

    findings = lint(m)
    errs = errors(findings)
    for f in findings:
        print(f)
    if errs:
        print(f"\n{len(errs)} lint error(s). Fix the manifest before launching agents.")
        return 1

    from .engine import Engine
    r = _runner_for(cfg, args.runner)
    audit_runner = r
    if cfg.get("audit_runner"):
        audit_runner = _runner_for(cfg, cfg.get("audit_runner"))
    if not m.default_model and cfg.get("default_model"):
        m.default_model = cfg.get("default_model")
    if not m.audit_model and cfg.get("audit_model"):
        m.audit_model = cfg.get("audit_model")

    state = State(state_path_for(path))
    engine = Engine(m, state, cfg, r, audit_runner)

    if not args.no_dash:
        from .dashboard import ensure_running
        ensure_running(cfg.warden_dir, cfg.project_root, int(cfg.get("dashboard_port")))

    print(f"Launching wave '{m.name}' with runner={r.name}"
          + (f", model={m.default_model}" if m.default_model else "")
          + f", parallel={m.max_parallel}")
    code = engine.run()
    print()
    print(engine.status_report())
    if code == 0:
        print("\nAll units succeeded. Branches are ready:")
        for u in m.units:
            if u.mode == "edit":
                print(f"  warden/{m.name}/{u.id}")
        print("Next:")
        print(f"  warden digest --manifest {path.name}      # evidence-ranked review queue + merge order")
        print(f"  warden integrate --manifest {path.name}   # verified merge train (never touches base)")
    else:
        print("\nSome units did not succeed. Inspect logs under .warden/logs/, then")
        print(f"  warden reset --manifest {path.name} --unit <id>   # and re-run")
    return code


def cmd_verify(args) -> int:
    cfg = Config.load()
    from .models import resolve_or_fail
    from .verify import verify_branch
    r = _runner_for(cfg, args.runner)
    model = args.model or cfg.get("audit_model") or cfg.get("default_model") or ""
    if model:
        model = resolve_or_fail(model, r.list_models(), cfg.get("model_aliases") or {}, "audit model")
    goal = args.goal
    if goal.startswith("@"):
        goal = Path(goal[1:]).read_text(encoding="utf-8", errors="replace")
    touches = [t.strip() for t in (args.touches or "").split(",") if t.strip()]
    report = verify_branch(
        cfg, r, args.branch, base_ref=args.base, model=model,
        checks=args.check or [], goal=goal, touches=touches, quiet=args.json)
    if args.json:
        print(report.to_json())
    else:
        print()
        print(report.to_markdown())
    return report.exit_code


def cmd_digest(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)
    state = State(state_path_for(path))
    from .digest import build_digest
    d = build_digest(cfg, m, state)
    if args.json:
        print(d.to_json())
    else:
        print(d.to_markdown())
    if args.out:
        Path(args.out).write_text(d.to_markdown() + "\n", encoding="utf-8")
        print(f"\nwritten to {args.out}", file=sys.stderr)
    return 0


def cmd_integrate(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)
    state = State(state_path_for(path))
    from .digest import run_integration
    order = [u.strip() for u in (args.order or "").split(",") if u.strip()] or None
    report = run_integration(cfg, m, state, checks=args.check or [], order=order,
                             quiet=args.json)
    if args.json:
        print(report.to_json())
    else:
        print()
        print(report.to_markdown())
    return 0 if report.ok else 1


def cmd_steer(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)
    from .events import EventLog
    from .steering import SteeringChannel
    ch = SteeringChannel(cfg.warden_dir, m.name)
    ev = EventLog(cfg.logs_dir, m.name)

    known = {u.id for u in m.units}
    if args.all:
        targets = [u.id for u in m.units if u.mode == "edit"]
        # `steer --all "msg"` binds the message to the unit positional.
        if args.unit and not args.message:
            args.message, args.unit = args.unit, ""
    else:
        if not args.unit:
            print("error: give a unit id or --all", file=sys.stderr)
            return 1
        if args.unit not in known:
            print(f"error: unknown unit '{args.unit}' (units: {', '.join(sorted(known))})",
                  file=sys.stderr)
            return 1
        targets = [args.unit]

    if args.list:
        for uid in targets:
            msgs = ch.messages(uid)
            held = " [HELD]" if ch.is_held(uid) else ""
            print(f"{uid}{held}: {len(msgs)} message(s)")
            for msg in msgs:
                note = f"  ack: {msg.get('ack', '')}" if msg.get("ack") else ""
                print(f"  [{msg['id']}] ({msg['status']}) {msg['msg']}{note}")
        return 0
    if args.release:
        for uid in targets:
            ch.release(uid)
            ev.emit(event="steering_released", unit=uid, by="cli")
            print(f"{uid}: released; it resumes at its current boundary")
        return 0

    acted = False
    if args.message:
        for uid in targets:
            mid = ch.send(uid, args.message, by="cli")
            ev.emit(event="steering_sent", unit=uid, id=mid, msg=args.message[:200], by="cli")
            print(f"{uid}: sent [{mid}]. Delivery: inbox check / next tool call (hooked "
                  "runners) / next attempt boundary (guaranteed).")
        acted = True
    if args.hold:
        for uid in targets:
            ch.hold(uid, args.message or "held by operator")
            ev.emit(event="steering_hold", unit=uid, by="cli")
            print(f"{uid}: will pause at its next safe boundary (release with --release)")
        acted = True
    if not acted:
        print("error: nothing to do (give a message, --hold, --release, or --list)",
              file=sys.stderr)
        return 1
    return 0


def cmd_status(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)
    state = State(state_path_for(path))
    from .engine import Engine
    from .runners import get_runner
    engine = Engine.__new__(Engine)  # report-only: no runner/model resolution needed
    engine.m, engine.state = m, state
    engine.runner = get_runner("mock")
    if args.json:
        units = []
        for u in m.units:
            current = state.unit(u.id)
            unit = {
                "id": u.id,
                "status": current.get("status", "pending"),
                "depends_on": u.depends_on,
                "attempts": current.get("attempts", 0),
            }
            for field in ("audit", "error", "started_at", "finished_at"):
                if field in current:
                    unit[field] = current[field]
            units.append(unit)
        print(json.dumps({
            "wave": m.name,
            "base_branch": m.base_branch,
            "max_parallel": m.max_parallel,
            "units": units,
        }, sort_keys=True))
    else:
        print(engine.status_report())
    return 0


def cmd_reset(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    state = State(state_path_for(path))
    if args.unit:
        state.reset(args.unit)
        print(f"reset {args.unit} -> pending")
    else:
        state.reset()
        print("reset all units -> pending")
    return 0


def cmd_clean(args) -> int:
    cfg = Config.load()
    path = _resolve_manifest_path(cfg, args.manifest)
    m = Manifest.load(path)
    from .gitutil import remove_worktrees
    removed = remove_worktrees(cfg.project_root, cfg.worktree_root, m.name,
                               [u.id for u in m.units if u.mode == "edit"])
    for r in removed:
        print(f"removed worktree {r}")
    if not removed:
        print("no worktrees to remove")
    return 0


def cmd_dash(args) -> int:
    cfg = Config.load()
    from .dashboard import serve
    serve(cfg.warden_dir, cfg.project_root, args.port or int(cfg.get("dashboard_port")))
    return 0


def cmd_demo(args) -> int:
    from .demo import run_demo
    return run_demo(open_dashboard=not args.no_dash, port=args.port or 8999)


# --------------------------------------------------------------------------- #

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="warden",
        description="Audit-gated multi-agent orchestration for coding agents.",
    )
    ap.add_argument("--version", action="version", version=f"warden {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create .warden/config.json in this repo")
    p.add_argument("--runner", default="", help="claude | codex | cursor | opencode | mock")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("models", help="list the active runner's models, or resolve a fuzzy name")
    p.add_argument("query", nargs="*", help="imprecise model name to resolve, e.g. 'opus thinking'")
    p.add_argument("--runner", default="")
    p.set_defaults(fn=cmd_models)

    p = sub.add_parser("plan", help="compile a spec/tickets into a lintable manifest via a read-only agent")
    p.add_argument("--spec", default="", help="path to a spec/PRD markdown file")
    p.add_argument("--tickets", default="", help="directory of ticket .md files (to-tickets output)")
    p.add_argument("--prompt", default="", help="additional planning instructions")
    p.add_argument("--name", default="", help="override the wave name")
    p.add_argument("--model", default="", help="model for the compiler agent (fuzzy ok)")
    p.add_argument("--runner", default="")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("lint", help="check a manifest against lesson-derived authoring rules")
    p.add_argument("--manifest", required=True)
    p.set_defaults(fn=cmd_lint)

    p = sub.add_parser("run", help="launch (or resume) a wave")
    p.add_argument("--manifest", required=True)
    p.add_argument("--runner", default="")
    p.add_argument("--no-dash", action="store_true", help="do not start/open the dashboard")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("verify", help="audit ANY agent-produced branch: clean-room re-checks + independent audit verdict")
    p.add_argument("branch", help="the branch to verify")
    p.add_argument("--base", default="", help="ref the branch forked from (default HEAD; merge-base is used)")
    p.add_argument("--check", action="append", help="deterministic command to re-run in the clean room (repeatable)")
    p.add_argument("--goal", default="", help="what the branch was supposed to do (text or @file)")
    p.add_argument("--touches", default="", help="comma-separated declared file scope (optional)")
    p.add_argument("--model", default="", help="audit model (fuzzy ok; defaults to audit_model)")
    p.add_argument("--runner", default="")
    p.add_argument("--json", action="store_true", help="machine-readable report on stdout")
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("digest", help="the morning queue: evidence-ranked branches, conflict matrix, merge order")
    p.add_argument("--manifest", required=True)
    p.add_argument("--json", action="store_true", help="machine-readable digest on stdout")
    p.add_argument("--out", default="", help="also write the markdown digest to this file")
    p.set_defaults(fn=cmd_digest)

    p = sub.add_parser("integrate", help="build a verified merge train on warden/<wave>/integration (never touches base)")
    p.add_argument("--manifest", required=True)
    p.add_argument("--check", action="append", help="final command to run on the assembled train (repeatable)")
    p.add_argument("--order", default="", help="comma-separated unit order override (default: digest order)")
    p.add_argument("--json", action="store_true", help="machine-readable report on stdout")
    p.set_defaults(fn=cmd_integrate)

    p = sub.add_parser("steer", help="send instructions to a RUNNING unit without stopping it (or hold/release it)")
    p.add_argument("unit", nargs="?", default="", help="target unit id")
    p.add_argument("message", nargs="?", default="", help="the instruction (quote it)")
    p.add_argument("--manifest", required=True)
    p.add_argument("--all", action="store_true", help="target every edit unit in the wave")
    p.add_argument("--hold", action="store_true", help="pause the unit at its next safe boundary")
    p.add_argument("--release", action="store_true", help="resume a held unit")
    p.add_argument("--list", action="store_true", help="show the unit's steering ledger")
    p.set_defaults(fn=cmd_steer)

    p = sub.add_parser("status", help="print unit states for a wave")
    p.add_argument("--manifest", required=True)
    p.add_argument("--json", action="store_true", help="machine-readable unit states on stdout")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("reset", help="reset failed units (or the whole wave) to pending")
    p.add_argument("--manifest", required=True)
    p.add_argument("--unit", default="")
    p.set_defaults(fn=cmd_reset)

    p = sub.add_parser("clean", help="remove a wave's worktrees")
    p.add_argument("--manifest", required=True)
    p.set_defaults(fn=cmd_clean)

    p = sub.add_parser("dash", help="serve the live dashboard (foreground)")
    p.add_argument("--port", type=int, default=0)
    p.set_defaults(fn=cmd_dash)

    p = sub.add_parser("demo", help="run a full wave in a sandbox repo with the mock runner (no API key)")
    p.add_argument("--no-dash", action="store_true")
    p.add_argument("--port", type=int, default=0)
    p.set_defaults(fn=cmd_demo)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except WardenError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
