"""Live wave observatory.

Serves a local dashboard with four synchronized live views over every
manifest run under `.warden/`:
  - TIMELINE: gantt of all units (bars from state started/finished_at,
    dependency arrows, live "now" cursor, audit/attempt chips)
  - GRAPH: coordinator->unit dependency DAG, colored by live status, with the
    CURRENT TOOL each running agent is using (from <run>.events.jsonl)
  - UNITS: detail drawer per unit with meta, commits, live agent/audit logs
    and the structured event trace as a waterfall
  - FEEDS: extra live feeds registered in .warden/feeds.json

Data sources (all produced by the engine; nothing simulated):
  .warden/*.manifest.json + *.state.json    unit config + lifecycle
  .warden/logs/<run>.events.jsonl           structured event stream
  .warden/logs/<unit>.log / .audit.log      raw streams (drawer tails)

Zero external deps; stdlib http.server only.
"""
from __future__ import annotations

import json
import subprocess
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .events import EventLog
from .steering import SteeringChannel


def _git(args: list[str], cwd: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "--no-pager"] + args, cwd=str(cwd), capture_output=True, text=True, timeout=15
        )
        return out.stdout.strip()
    except Exception as e:  # noqa: BLE001
        return f"(git error: {e})"


def _read_tail(path: Path, max_chars: int) -> str:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        return raw[-max_chars:]
    except Exception:
        return ""


class Data:
    """All filesystem access, rooted at one project's .warden directory."""

    def __init__(self, warden_dir: Path, project_root: Path):
        self.root = warden_dir
        self.repo = project_root
        self.logs = warden_dir / "logs"
        self.feeds_file = warden_dir / "feeds.json"
        self._events_cache: dict[str, tuple[float, int, list[dict]]] = {}

    def _load_feeds(self) -> list[dict]:
        try:
            return json.loads(self.feeds_file.read_text(encoding="utf-8"))
        except Exception:
            return []

    def unit_log_path(self, uid: str, kind: str) -> Path:
        return self.logs / (f"{uid}.audit.log" if kind == "audit" else f"{uid}.log")

    def read_events(self, run: str) -> list[dict]:
        path = self.logs / f"{run}.events.jsonl"
        try:
            st = path.stat()
        except OSError:
            return []
        key = (st.st_mtime, st.st_size)
        cached = self._events_cache.get(run)
        if cached and (cached[0], cached[1]) == key:
            return cached[2]
        events: list[dict] = []
        try:
            for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    events.append(json.loads(ln))
                except Exception:
                    continue
        except Exception:
            return []
        self._events_cache[run] = (st.st_mtime, st.st_size, events)
        return events

    def _unit_event_summary(self, events: list[dict], uid: str, status: str) -> dict:
        tools = audit_tools = 0
        last_tool = None
        verdicts: list[str] = []
        for e in events:
            if e.get("unit") != uid:
                continue
            ev = e.get("event")
            if ev == "tool_call":
                if e.get("role") == "auditor":
                    audit_tools += 1
                else:
                    tools += 1
                last_tool = e
            elif ev == "audit_verdict":
                verdicts.append(e.get("verdict", "?"))
        out: dict = {"tool_calls": tools, "audit_tool_calls": audit_tools,
                     "audit_verdicts": verdicts}
        if last_tool and status == "running":
            out["now_tool"] = last_tool.get("tool", "?")
            out["now_arg"] = last_tool.get("arg", "")
            out["now_role"] = last_tool.get("role", "worker")
            out["now_ts"] = last_tool.get("ts")
        return out

    def _unit_row(self, uid: str, st: dict, cfg: dict, run: str, events: list[dict]) -> dict:
        branch = st.get("branch") or f"warden/{run}/{uid}"
        wt = st.get("worktree")
        commits: list[str] = []
        dirty = ""
        if wt and Path(wt).exists():
            base = st.get("base_commit")
            commits = [
                c for c in _git(
                    ["log", "--format=%h %s", f"{base}..HEAD"] if base else ["log", "--format=%h %s", "-n", "6"],
                    Path(wt),
                ).splitlines()
                if c and "git error" not in c
            ][:12]
            dirty = _git(["status", "--porcelain"], Path(wt))
        row = {
            "id": uid,
            "run": run,
            "status": st.get("status", "pending"),
            "attempts": st.get("attempts", 0),
            "branch": branch,
            "base": cfg.get("base") or "",
            "depends_on": cfg.get("depends_on", []),
            "goal": (cfg.get("goal") or "")[:280],
            "touches": cfg.get("touches", []),
            "started_at": st.get("started_at"),
            "finished_at": st.get("finished_at"),
            "audit": st.get("audit", ""),
            "error": (st.get("error") or "")[:300],
            "commits": commits,
            "dirty": bool(dirty.strip()) if isinstance(dirty, str) else False,
        }
        row.update(self._unit_event_summary(events, uid, row["status"]))
        return row

    def _steering(self, run: str) -> SteeringChannel:
        return SteeringChannel(self.root, run)

    def _steer_row(self, run: str, uid: str) -> dict:
        ch = self._steering(run)
        msgs = ch.messages(uid)
        return {"steer_pending": sum(1 for m in msgs if m["status"] != "acked"),
                "steer_total": len(msgs),
                "steer_held": ch.is_held(uid)}

    def collect_state(self) -> dict:
        units = []
        run_names = []
        for mf_path in sorted(self.root.glob("*.manifest.json")):
            st_path = mf_path.with_suffix(mf_path.suffix + ".state.json")
            try:
                manifest = json.loads(mf_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            try:
                state = json.loads(st_path.read_text(encoding="utf-8"))
            except Exception:
                state = {}
            run = mf_path.name.replace(".manifest.json", "")
            events_run = manifest.get("name") or run
            if run not in run_names:
                run_names.append(run)
            events = self.read_events(events_run)
            units_cfg = {u["id"]: u for u in manifest.get("units", [])}
            seen = set()
            for uid, st in (state.get("units") or {}).items():
                seen.add(uid)
                row = self._unit_row(uid, st, units_cfg.get(uid, {}), run, events)
                row["events_run"] = events_run
                row.update(self._steer_row(events_run, uid))
                units.append(row)
            for uid, cfg in units_cfg.items():
                if uid not in seen:
                    row = self._unit_row(uid, {"status": "pending"}, cfg, run, events)
                    row["events_run"] = events_run
                    row.update(self._steer_row(events_run, uid))
                    units.append(row)

        extras = []
        for e in self._load_feeds():
            p = Path(e.get("path", ""))
            extras.append({
                "id": e.get("id", "?"),
                "title": e.get("title", e.get("id", "?")),
                "status": e.get("status", "live"),
                "text": _read_tail(p, 2200) if p.exists() else "(no output yet)",
            })

        return {
            "runs": run_names,
            "main": {
                "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"], self.repo),
                "head": _git(["rev-parse", "--short", "HEAD"], self.repo),
                "dirty_files": len([l for l in _git(["status", "--porcelain"], self.repo).splitlines() if l.strip()]),
            },
            "units": units,
            "extras": extras,
        }

    def unit_events(self, run: str, uid: str) -> list[dict]:
        return [e for e in self.read_events(run) if e.get("unit") == uid]

    def steering_state(self, run: str, uid: str) -> dict:
        ch = self._steering(run)
        return {"messages": ch.messages(uid), "held": ch.is_held(uid)}

    def steer(self, run: str, uid: str, action: str, msg: str) -> dict:
        ch = self._steering(run)
        ev = EventLog(self.logs, run)
        if action == "send" and msg.strip():
            mid = ch.send(uid, msg, by="dashboard")
            ev.emit(event="steering_sent", unit=uid, id=mid, msg=msg[:200], by="dashboard")
            return {"ok": True, "id": mid}
        if action == "hold":
            ch.hold(uid, msg or "held from dashboard")
            ev.emit(event="steering_hold", unit=uid, by="dashboard")
            return {"ok": True}
        if action == "release":
            ch.release(uid)
            ev.emit(event="steering_released", unit=uid, by="dashboard")
            return {"ok": True}
        return {"ok": False, "error": "unknown action or empty message"}


PAGE = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8"/>
<title>Warden</title>
<style>
  :root {
    color-scheme: dark;
    --bg:#0b0e14; --panel:#11151d; --panel2:#161b26; --line:#232a38; --line2:#2e3748;
    --txt:#dbe2ec; --dim:#8b96a8; --faint:#5b6577;
    --green:#3fb950; --yellow:#e3b341; --red:#f85149; --blue:#58a6ff; --purple:#bc8cff; --cyan:#76e3ea;
    --mono:'Cascadia Code','Consolas',monospace;
  }
  * { box-sizing:border-box; margin:0; }
  body { background:var(--bg); color:var(--txt); font:14px/1.5 'Segoe UI',system-ui,sans-serif; padding:0 0 40px; }

  header { position:sticky; top:0; z-index:50; background:linear-gradient(var(--bg) 82%, transparent);
           padding:14px 26px 8px; }
  .brand { display:flex; align-items:baseline; gap:12px; flex-wrap:wrap; }
  .brand h1 { font-size:17px; font-weight:650; letter-spacing:.02em; }
  .brand h1 b { color:var(--blue); font-weight:650; }
  .brand .sub { color:var(--dim); font-size:12px; }
  .statbar { display:flex; gap:8px; margin-top:10px; flex-wrap:wrap; align-items:center; }
  .chip { display:inline-flex; align-items:center; gap:7px; background:var(--panel); border:1px solid var(--line);
          border-radius:20px; padding:4px 13px; font-size:12px; color:var(--dim); }
  .chip b { color:var(--txt); font-size:14px; }
  .chip .dot { width:8px; height:8px; border-radius:4px; }
  .tabs { display:flex; gap:4px; margin-top:12px; border-bottom:1px solid var(--line); }
  .tab { padding:7px 16px 9px; font-size:13px; color:var(--dim); cursor:pointer; border:none; background:none;
         border-bottom:2px solid transparent; font-family:inherit; }
  .tab:hover { color:var(--txt); }
  .tab.on { color:var(--txt); border-bottom-color:var(--blue); font-weight:600; }

  main { padding:16px 26px 0; }
  section.view { display:none; } section.view.on { display:block; }

  .c-succeeded { color:var(--green); } .c-running { color:var(--yellow); }
  .c-failed { color:var(--red); } .c-pending,.c-blocked { color:var(--faint); }
  .pulse { animation:pulse 1.4s ease-in-out infinite; }
  @keyframes pulse { 50% { opacity:.35; } }

  .lane-svg { width:100%; display:block; }
  .runblock { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 16px 8px; margin-bottom:14px; }
  .runblock .rn { font:600 13px var(--mono); color:var(--blue); margin-bottom:4px; }
  .legend { display:flex; gap:18px; margin:6px 2px 14px; color:var(--dim); font-size:11.5px; flex-wrap:wrap; }
  .legend i { display:inline-block; width:14px; height:8px; border-radius:2px; margin-right:6px; vertical-align:1px; }

  .graphwrap { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:16px; overflow-x:auto; margin-bottom:14px; }
  .gnode { position:absolute; border:1px solid var(--line2); border-radius:9px; background:var(--panel2);
           padding:7px 11px 6px; cursor:pointer; transition:border-color .15s; overflow:hidden; }
  .gnode:hover { border-color:var(--blue); }
  .gnode .nm { font:600 12px var(--mono); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; display:flex; gap:7px; align-items:center; }
  .gnode .nm .dot { width:8px; height:8px; border-radius:4px; flex:none; }
  .gnode .mt { font-size:10px; color:var(--dim); margin-top:3px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .gnode .tool { font:10.5px var(--mono); color:var(--cyan); margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }

  .ugrid { display:grid; grid-template-columns:repeat(auto-fill,minmax(330px,1fr)); gap:10px; }
  .ucard { background:var(--panel); border:1px solid var(--line); border-radius:11px; padding:11px 13px; cursor:pointer;
           transition:border-color .15s; }
  .ucard:hover { border-color:var(--blue); }
  .ucard .hd { display:flex; align-items:center; gap:8px; }
  .ucard .nm { font:600 13px var(--mono); flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .badge { font-size:9.5px; padding:2px 9px; border-radius:10px; border:1px solid; text-transform:uppercase; letter-spacing:.06em; flex:none; }
  .b-succeeded { color:var(--green); border-color:var(--green); }
  .b-running { color:var(--yellow); border-color:var(--yellow); }
  .b-failed { color:var(--red); border-color:var(--red); }
  .b-pending,.b-blocked { color:var(--faint); border-color:var(--faint); }
  .ucard .mt { color:var(--dim); font-size:11px; margin-top:5px; }
  .ucard .tool { font:11px var(--mono); color:var(--cyan); margin-top:4px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }

  .drawer { position:fixed; top:0; right:0; bottom:0; width:min(880px,92vw); background:var(--panel);
            border-left:1px solid var(--line2); z-index:100; overflow-y:auto; padding:20px 24px 40px;
            box-shadow:-30px 0 60px rgba(0,0,0,.5); display:none; }
  .drawer.on { display:block; }
  .drawer .close { position:sticky; top:0; float:right; background:var(--panel2); border:1px solid var(--line);
                   color:var(--dim); border-radius:8px; padding:4px 12px; cursor:pointer; font-family:inherit; }
  .drawer h3 { font:650 16px var(--mono); margin-bottom:2px; }
  .drawer .meta { color:var(--dim); font-size:12px; margin:2px 0 12px; line-height:1.7; }
  .drawer .meta code { color:var(--blue); font-family:var(--mono); font-size:11.5px; }
  .goalbox { background:var(--panel2); border:1px solid var(--line); border-radius:8px; padding:9px 12px;
             font-size:12.5px; color:var(--dim); margin-bottom:14px; }
  .commits { font:11.5px var(--mono); margin-bottom:14px; }
  .commits div { color:#a5d6ff; padding:1px 0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .wf { margin-bottom:16px; }
  .wfrow { display:flex; align-items:center; gap:8px; padding:2.5px 0; font-size:11.5px; }
  .wfrow .lbl { width:300px; flex:none; font-family:var(--mono); color:var(--dim); white-space:nowrap; overflow:hidden;
                text-overflow:ellipsis; display:flex; gap:6px; align-items:center; }
  .wfrow .lbl .sq { width:8px; height:8px; border-radius:2px; flex:none; }
  .wfrow .track { flex:1; height:14px; background:#0d1119; border-radius:3px; position:relative; }
  .wfrow .track i { position:absolute; top:3px; height:8px; border-radius:2px; min-width:3px; }
  .wfrow .dur { width:52px; flex:none; text-align:right; color:var(--faint); font-size:10.5px; }
  .log { background:#0a0d13; border:1px solid var(--line); border-radius:8px; padding:9px 12px; font:11.5px/1.5 var(--mono);
         white-space:pre-wrap; word-break:break-word; overflow-y:auto; max-height:46vh; }
  .log.audit { max-height:26vh; border-color:#3d2d10; }
  .loglabel { font-size:10px; color:var(--faint); text-transform:uppercase; letter-spacing:.08em; margin:14px 0 5px; }
  .empty { color:var(--faint); font-style:italic; font-size:12px; }

  .steerbox { background:var(--panel2); border:1px solid var(--line2); border-radius:10px; padding:11px 13px; margin:4px 0 16px; }
  .steerbox .hint { font-size:11px; color:var(--faint); margin-top:6px; }
  .steerbox textarea { width:100%; background:#0a0d13; color:var(--txt); border:1px solid var(--line);
                       border-radius:7px; padding:7px 10px; font:12px var(--mono); resize:vertical; min-height:40px; }
  .steerbox .row { display:flex; gap:8px; margin-top:8px; align-items:center; }
  .sbtn { background:#1b2a45; border:1px solid #2f5a8f; color:#9ecbff; border-radius:7px; padding:5px 14px;
          cursor:pointer; font:600 12px 'Segoe UI',system-ui,sans-serif; }
  .sbtn:hover { background:#22375c; }
  .sbtn.warn { background:#3a2417; border-color:#8f5a2f; color:#ffc599; }
  .sbtn.warn:hover { background:#4a2f1d; }
  .smsg { display:flex; gap:8px; font:11.5px var(--mono); padding:2px 0; align-items:baseline; }
  .smsg .sid { color:var(--faint); flex:none; }
  .smsg .stat { flex:none; font-size:9.5px; padding:1px 8px; border-radius:8px; border:1px solid; text-transform:uppercase; }
  .st-sent { color:#e3b341; border-color:#e3b341; } .st-delivered { color:#58a6ff; border-color:#58a6ff; }
  .st-acked { color:#3fb950; border-color:#3fb950; }
  .b-held { color:#ff9bce; border-color:#ff9bce; }
  .xgrid { display:grid; grid-template-columns:repeat(auto-fill,minmax(430px,1fr)); gap:10px; }
  .xcard { background:var(--panel); border:1px solid var(--line); border-radius:11px; padding:10px 13px; }
  .xcard .hd { display:flex; gap:8px; align-items:center; margin-bottom:6px; }
  .xcard .nm { font-weight:600; font-size:13px; }
  .xcard .log { max-height:170px; }
  .overlay { position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:90; display:none; }
  .overlay.on { display:block; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>War<b>den</b></h1>
    <span class="sub" id="mainline">connecting...</span>
  </div>
  <div class="statbar" id="statbar"></div>
  <div class="tabs">
    <button class="tab on" data-v="timeline" onclick="setTab('timeline')">Timeline</button>
    <button class="tab" data-v="graph" onclick="setTab('graph')">Agent graph</button>
    <button class="tab" data-v="units" onclick="setTab('units')">Units</button>
    <button class="tab" data-v="feeds" onclick="setTab('feeds')">Live feeds</button>
  </div>
</header>
<main>
  <section class="view on" id="v-timeline"></section>
  <section class="view" id="v-graph"></section>
  <section class="view" id="v-units"><div class="ugrid" id="ugrid"></div></section>
  <section class="view" id="v-feeds"><div class="xgrid" id="xgrid"></div></section>
</main>
<div class="overlay" id="overlay" onclick="closeDrawer()"></div>
<div class="drawer" id="drawer"></div>

<script>
let S = { units: [], extras: [], runs: [], main: {branch:'', head:'', dirty_files:0} };
let TAB = 'timeline';
let OPEN = null;
const C = { succeeded:'#3fb950', running:'#e3b341', failed:'#f85149', pending:'#5b6577', blocked:'#8957e5' };
const TOOLC = { worker:'#76e3ea', auditor:'#bc8cff' };

function esc(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;'); }
function fmtDur(s){ if(s==null) return '-'; if(s<90) return Math.round(s)+'s'; return (s/60).toFixed(1)+'m'; }
function fmtClock(ts){ return new Date(ts*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}); }

function setTab(t){
  TAB = t;
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('on', b.dataset.v===t));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('on', v.id==='v-'+t));
  render();
}

function renderHeader(){
  const by = {};
  S.units.forEach(u => by[u.status] = (by[u.status]||0)+1);
  const running = S.units.filter(u => u.status==='running');
  let chips = ['succeeded','running','failed','pending','blocked']
    .filter(k => by[k])
    .map(k => `<span class="chip"><span class="dot" style="background:${C[k]}"></span><b>${by[k]}</b>${k}</span>`);
  running.forEach(u => {
    if (u.now_tool) chips.push(
      `<span class="chip" style="border-color:#2b4a52"><span class="dot pulse" style="background:${TOOLC[u.now_role]||'#76e3ea'}"></span>` +
      `<b style="font-family:var(--mono);font-size:12px">${esc(u.id)}</b>` +
      `<span style="font-family:var(--mono)">${esc(u.now_role==='auditor'?'audit / ':'')}${esc(u.now_tool)}${u.now_arg?' / '+esc(u.now_arg.split(/[\\\\/]/).pop()):''}</span></span>`);
  });
  document.getElementById('statbar').innerHTML = chips.join('');
  document.getElementById('mainline').textContent =
    `${S.runs.join(' + ')} | ${S.main.branch}@${S.main.head} (${S.main.dirty_files} dirty) | ${new Date().toLocaleTimeString()}`;
}

function renderTimeline(){
  const el = document.getElementById('v-timeline');
  const byRun = {};
  S.units.forEach(u => { (byRun[u.run] = byRun[u.run] || []).push(u); });
  let html = '';
  for (const run of Object.keys(byRun)) {
    const rows = byRun[run].filter(u => u.started_at || u.status!=='pending' || (u.depends_on||[]).length);
    const started = rows.filter(u => u.started_at);
    if (!rows.length) continue;
    const t0 = started.length ? Math.min(...started.map(u => u.started_at)) : Date.now()/1000;
    const now = Date.now()/1000;
    const anyRunning = rows.some(u => u.status==='running');
    const tEnd = Math.max(anyRunning ? now : 0, ...rows.map(u => u.finished_at || u.started_at || t0), t0 + 60);
    const span = Math.max(tEnd - t0, 60);
    html += `<div class="runblock"><div class="rn">${esc(run)}</div>${ganttSVG(rows, t0, span, anyRunning ? now : null, run)}</div>`;
  }
  html += `<div class="legend">
    <span><i style="background:${C.succeeded}"></i>succeeded</span>
    <span><i style="background:${C.running}"></i>running</span>
    <span><i style="background:${C.failed}"></i>failed</span>
    <span><i style="background:transparent;border:1.2px dashed ${C.pending}"></i>pending / queued</span>
    <span><i style="background:${C.blocked}"></i>blocked</span>
    <span style="color:var(--faint)">bars: start to finish / arrows: depends_on / click a row for the full trace</span></div>`;
  el.innerHTML = html || '<div class="empty">no runs found</div>';
}

function ganttSVG(rows, t0, span, now, run){
  rows = rows.slice().sort((a,b) => (a.started_at||9e12) - (b.started_at||9e12));
  const LBL = 200, W = 1180, PW = W - LBL - 70, LH = 30, TOP = 20;
  const H = TOP + rows.length*LH + 8;
  const x = t => LBL + Math.max(0, Math.min(1, (t - t0)/span)) * PW;
  const yC = i => TOP + i*LH + LH/2;
  const idx = {}; rows.forEach((r,i) => idx[r.id] = i);
  let s = `<svg class="lane-svg" viewBox="0 0 ${W} ${H}">`;
  const step = span > 3600 ? 900 : span > 1200 ? 300 : 60;
  for (let t = 0; t <= span; t += step)
    s += `<line x1="${x(t0+t)}" y1="${TOP-4}" x2="${x(t0+t)}" y2="${H-4}" stroke="#1c2330"/>` +
         `<text x="${x(t0+t)+3}" y="${TOP-7}" font-size="9" fill="#5b6577">${t>=3600?(t/3600)+'h':Math.round(t/60)+'m'}</text>`;
  rows.forEach((r,i) => { if (i%2) s += `<rect x="0" y="${TOP+i*LH}" width="${W}" height="${LH}" fill="#ffffff05"/>`; });
  rows.forEach(r => (r.depends_on||[]).forEach(d => {
    if (!(d in idx)) return;
    const dep = rows[idx[d]];
    const de = dep.finished_at || dep.started_at; if (!de) return;
    const st = r.started_at || de;
    const x1 = x(de), y1 = yC(idx[d]), x2 = x(st), y2 = yC(idx[r.id]);
    const xm = x2 > x1+12 ? (x1+x2)/2 : x1+6;
    s += `<path d="M ${x1} ${y1} L ${xm} ${y1} L ${xm} ${y2} L ${x2} ${y2}" fill="none" stroke="#3a4557" stroke-width="1.2"/>` +
         `<path d="M ${x2} ${y2} l -6 -3.5 v 7 z" fill="#3a4557"/>`;
  }));
  rows.forEach((r,i) => {
    const col = C[r.status] || C.pending;
    s += `<g style="cursor:pointer" onclick="openDrawer('${esc(run)}','${esc(r.id)}')">`;
    s += `<rect x="0" y="${TOP+i*LH}" width="${W}" height="${LH}" fill="transparent"/>`;
    s += `<text x="8" y="${yC(i)+4}" font-size="11.5" font-family="var(--mono)" fill="${r.status==='running'?'#e3b341':'#8b96a8'}">${esc(r.id)}</text>`;
    if (r.started_at) {
      const end = r.finished_at || (now || r.started_at + 30);
      const bx = x(r.started_at), bw = Math.max(5, x(end)-bx);
      const dash = r.status==='running' ? ' stroke-dasharray="4 3" stroke="#e3b341" fill-opacity="0.65"' : '';
      s += `<rect x="${bx}" y="${yC(i)-8}" width="${bw}" height="16" rx="4" fill="${col}"${dash} class="${r.status==='running'?'pulse':''}"/>`;
      let lbl = r.finished_at ? fmtDur(r.finished_at - r.started_at) : ('att '+r.attempts+' / live');
      if (r.audit==='pass') lbl += ' / audit ok'; else if (r.audit==='fail') lbl += ' / audit FAIL';
      s += `<text x="${bx+bw+7}" y="${yC(i)+4}" font-size="9.5" fill="${r.status==='running'?'#e3b341':'#5b6577'}">${esc(lbl)}</text>`;
    } else {
      s += `<rect x="${LBL}" y="${yC(i)-8}" width="90" height="16" rx="4" fill="none" stroke="#3a4557" stroke-dasharray="4 4"/>` +
           `<text x="${LBL+8}" y="${yC(i)+3.5}" font-size="9" fill="#5b6577">${r.status==='blocked'?'blocked':'queued'}${(r.depends_on||[]).length?' / '+r.depends_on.join(','):''}</text>`;
    }
    s += `</g>`;
  });
  if (now) s += `<line x1="${x(now)}" y1="${TOP-2}" x2="${x(now)}" y2="${H-4}" stroke="#58a6ff" stroke-width="1.2" stroke-dasharray="3 3"/>` +
                `<text x="${x(now)+4}" y="${TOP+8}" font-size="9" fill="#58a6ff">now</text>`;
  return s + '</svg>';
}

function layoutDAG(nodes, edges){
  const rank = {}; nodes.forEach(n => rank[n] = 0);
  for (let pass = 0; pass < nodes.length; pass++) {
    let moved = false;
    edges.forEach(([a,b]) => { if (rank[b] < rank[a]+1) { rank[b] = rank[a]+1; moved = true; } });
    if (!moved) break;
  }
  const byRank = {};
  nodes.forEach(n => (byRank[rank[n]] = byRank[rank[n]] || []).push(n));
  const NW = 210, NH = 56, GX = 70, GY = 18, pos = {};
  const maxCol = Math.max(...Object.values(byRank).map(a => a.length));
  const totalH = maxCol*(NH+GY);
  Object.keys(byRank).forEach(rk => {
    const col = byRank[rk], colH = col.length*(NH+GY)-GY;
    col.forEach((n,i) => { pos[n] = { x: rk*(NW+GX)+10, y: (totalH-colH)/2 + i*(NH+GY) + 10 }; });
  });
  return { pos, W: (Object.keys(byRank).length)*(NW+GX)+20, H: totalH+20, NW, NH };
}

function renderGraph(){
  const el = document.getElementById('v-graph');
  const byRun = {};
  S.units.forEach(u => { (byRun[u.run] = byRun[u.run] || []).push(u); });
  let html = '';
  for (const run of Object.keys(byRun)) {
    const us = byRun[run];
    const COORD = 'coordinator';
    const nodes = [COORD, ...us.map(u => u.id)];
    const edges = [];
    us.forEach(u => {
      const deps = (u.depends_on||[]).filter(d => us.some(x => x.id===d));
      if (!deps.length) edges.push([COORD, u.id]);
      deps.forEach(d => edges.push([d, u.id]));
    });
    const L = layoutDAG(nodes, edges);
    let svg = `<svg width="${L.W}" height="${L.H}" style="position:absolute;inset:0;pointer-events:none">`;
    edges.forEach(([a,b]) => {
      const pa = L.pos[a], pb = L.pos[b];
      const x1 = pa.x + L.NW, y1 = pa.y + L.NH/2, x2 = pb.x, y2 = pb.y + L.NH/2;
      const dx = Math.max(26, (x2-x1)/2);
      const u2 = us.find(x => x.id===b);
      const hot = u2 && u2.status==='running';
      svg += `<path d="M ${x1} ${y1} C ${x1+dx} ${y1}, ${x2-dx} ${y2}, ${x2} ${y2}" fill="none" stroke="${hot?'#e3b341':'#3a4557'}" stroke-width="1.3"/>` +
             `<path d="M ${x2} ${y2} l -7 -4 v 8 z" fill="${hot?'#e3b341':'#3a4557'}"/>`;
    });
    svg += '</svg>';
    let nodesHtml = '';
    nodes.forEach(n => {
      const p = L.pos[n];
      if (n === COORD) {
        nodesHtml += `<div class="gnode" style="left:${p.x}px;top:${p.y}px;width:${L.NW}px;height:${L.NH}px;border-color:#2f5a8f;cursor:default">
          <div class="nm"><span class="dot" style="background:#58a6ff"></span>coordinator</div>
          <div class="mt">${esc(run)} / launches &amp; integrates</div></div>`;
        return;
      }
      const u = us.find(x => x.id===n);
      const col = C[u.status] || C.pending;
      let sub = u.status==='running'
        ? `attempt ${u.attempts} / ${u.tool_calls||0} tool calls`
        : u.status==='succeeded' ? `${fmtDur((u.finished_at||0)-(u.started_at||0))} / ${u.commits.length} commit${u.commits.length===1?'':'s'}${u.audit==='pass'?' / audit ok':''}`
        : u.status==='failed' ? `audit/gate failed after ${u.attempts} attempt${u.attempts===1?'':'s'}`
        : `${(u.touches||[]).length} files in scope`;
      if (u.steer_held) sub = 'HELD by operator / ' + sub;
      else if (u.steer_pending) sub += ` / steer ${u.steer_pending} pending`;
      const tool = (u.status==='running' && u.now_tool)
        ? `<div class="tool pulse">&#9656; ${esc(u.now_role==='auditor'?'audit: ':'')}${esc(u.now_tool)}${u.now_arg?' '+esc(u.now_arg.split(/[\\\\/]/).pop()):''}</div>` : '';
      nodesHtml += `<div class="gnode" style="left:${p.x}px;top:${p.y}px;width:${L.NW}px;min-height:${L.NH}px;border-color:${u.status==='running'?col:'var(--line2)'}"
        onclick="openDrawer('${esc(run)}','${esc(u.id)}')">
        <div class="nm"><span class="dot ${u.status==='running'?'pulse':''}" style="background:${col}"></span>${esc(u.id)}</div>
        <div class="mt">${esc(sub)}</div>${tool}</div>`;
    });
    html += `<div class="graphwrap"><div class="rn" style="font:600 13px var(--mono);color:var(--blue);margin-bottom:10px">${esc(run)}</div>
      <div style="position:relative;width:${L.W}px;height:${L.H}px">${svg}${nodesHtml}</div></div>`;
  }
  el.innerHTML = html || '<div class="empty">no runs found</div>';
}

function renderUnits(){
  const order = { running:0, failed:1, pending:2, blocked:3, succeeded:4 };
  const us = S.units.slice().sort((a,b) => (order[a.status]??5)-(order[b.status]??5) || a.id.localeCompare(b.id));
  document.getElementById('ugrid').innerHTML = us.map(u => `
    <div class="ucard" onclick="openDrawer('${esc(u.run)}','${esc(u.id)}')">
      <div class="hd"><span class="nm">${esc(u.id)}</span>${u.steer_held?'<span class="badge b-held">held</span>':''}${u.steer_pending?`<span class="badge b-running" title="steering pending">steer ${u.steer_pending}</span>`:''}<span class="badge b-${u.status}">${esc(u.status)}</span></div>
      <div class="mt">${esc(u.run)} / attempts ${u.attempts}${u.started_at&&u.finished_at?' / '+fmtDur(u.finished_at-u.started_at):''}${u.audit?' / audit '+(u.audit==='pass'?'ok':'FAIL'):''}${u.dirty?' / uncommitted!':''}</div>
      ${u.status==='running'&&u.now_tool?`<div class="tool pulse">&#9656; ${esc(u.now_role==='auditor'?'audit: ':'')}${esc(u.now_tool)}${u.now_arg?' '+esc(u.now_arg.split(/[\\\\/]/).pop()):''}</div>`:''}
      ${u.error?`<div class="mt" style="color:var(--red)">${esc(u.error.slice(0,120))}</div>`:''}
    </div>`).join('');
}

function renderFeeds(){
  document.getElementById('xgrid').innerHTML = (S.extras||[]).map(x => `
    <div class="xcard"><div class="hd"><span class="nm">${esc(x.title)}</span>
      <span class="badge b-${x.status==='succeeded'?'succeeded':x.status==='live'?'running':'pending'}">${esc(x.status)}</span></div>
      <div class="log">${esc(x.text)||'<span class=empty>no output yet</span>'}</div></div>`).join('')
    || '<div class="empty">none registered</div>';
}

async function openDrawer(run, id){
  OPEN = { run, id };
  document.getElementById('overlay').classList.add('on');
  document.getElementById('drawer').classList.add('on');
  await fillDrawer();
}
function closeDrawer(){
  OPEN = null;
  document.getElementById('overlay').classList.remove('on');
  document.getElementById('drawer').classList.remove('on');
}
async function fillDrawer(){
  if (!OPEN) return;
  const u = S.units.find(x => x.run===OPEN.run && x.id===OPEN.id);
  if (!u) return;
  let ev = [], log = '', alog = '', steer = {messages: [], held: false};
  try {
    const [re, rl, ra, rs] = await Promise.all([
      fetch(`/api/events?run=${encodeURIComponent(u.events_run||u.run)}&unit=${encodeURIComponent(OPEN.id)}`),
      fetch(`/api/log?unit=${encodeURIComponent(OPEN.id)}&kind=agent`),
      fetch(`/api/log?unit=${encodeURIComponent(OPEN.id)}&kind=audit`),
      fetch(`/api/steering?run=${encodeURIComponent(u.events_run||u.run)}&unit=${encodeURIComponent(OPEN.id)}`)]);
    ev = (await re.json()).events || [];
    log = (await rl.json()).text || '';
    alog = (await ra.json()).text || '';
    steer = await rs.json();
  } catch(e){}
  // The refresh loop re-renders the drawer; a half-typed steering message
  // must survive that.
  const prevBox = document.getElementById('steertext');
  const draft = prevBox ? prevBox.value : '';
  const hadFocus = prevBox && document.activeElement === prevBox;
  const dur = (u.started_at && u.finished_at) ? fmtDur(u.finished_at-u.started_at)
            : u.started_at ? fmtDur(Date.now()/1000-u.started_at)+' (live)' : '-';
  const d = document.getElementById('drawer');
  d.innerHTML = `
    <button class="close" onclick="closeDrawer()">x close</button>
    <h3>${esc(u.id)} <span class="badge b-${u.status}" style="vertical-align:3px">${esc(u.status)}</span></h3>
    <div class="meta">
      <code>${esc(u.branch)}</code>${u.base?' forked from <code>'+esc(u.base)+'</code>':''}<br>
      run ${esc(u.run)} / attempts ${u.attempts} / duration ${dur}
      ${(u.depends_on||[]).length?' / deps: '+u.depends_on.map(esc).join(', '):''}
      ${u.audit?' / audit <b class="c-'+(u.audit==='pass'?'succeeded':'failed')+'">'+u.audit.toUpperCase()+'</b>':''}
    </div>
    ${u.goal?`<div class="goalbox">${esc(u.goal)}${u.goal.length>=280?'...':''}</div>`:''}
    ${u.error?`<div class="goalbox" style="border-color:#5c2626;color:#f0a1a8">${esc(u.error)}</div>`:''}
    <div class="loglabel">steer this agent (mid-run, no restart)</div>
    <div class="steerbox">
      ${(steer.messages||[]).map(m=>`<div class="smsg"><span class="sid">[${esc(m.id)}]</span><span class="stat st-${esc(m.status)}">${esc(m.status)}</span><span>${esc(m.msg)}${m.ack?' <span style="color:var(--faint)">/ '+esc(m.ack)+'</span>':''}</span></div>`).join('')}
      <textarea id="steertext" rows="2" placeholder="e.g. prefer the v2 client in src/lib/http.py; skip the retry helper, it is being removed"></textarea>
      <div class="row">
        <button class="sbtn" onclick="steerSend()">send</button>
        ${steer.held
          ? '<button class="sbtn warn" onclick="steerAct(\'release\')">release (resume at boundary)</button>'
          : '<button class="sbtn warn" onclick="steerAct(\'hold\')">hold at next boundary</button>'}
        <span class="hint">delivery: agent inbox check / next tool call (hooked runners) / next attempt boundary (guaranteed)</span>
      </div>
    </div>
    <div class="loglabel">commits (unit-authored)</div>
    <div class="commits">${(u.commits||[]).map(c=>'<div>'+esc(c)+'</div>').join('')||'<span class="empty">no commits yet</span>'}</div>
    <div class="loglabel">event trace / attempts, tool calls, verdicts (${ev.length} events)</div>
    <div class="wf">${waterfall(ev, u)}</div>
    <div class="loglabel">agent log (live tail)</div>
    <div class="log" id="dlog">${esc(log)||'<span class="empty">no streamed text yet</span>'}</div>
    ${alog?`<div class="loglabel">audit agent</div><div class="log audit">${esc(alog)}</div>`:''}
  `;
  const dl = d.querySelector('#dlog'); if (dl) dl.scrollTop = dl.scrollHeight;
  const box = document.getElementById('steertext');
  if (box && draft) box.value = draft;
  if (box && hadFocus) { box.focus(); box.setSelectionRange(box.value.length, box.value.length); }
}

async function steerPost(action, msg){
  if (!OPEN) return;
  const u = S.units.find(x => x.run===OPEN.run && x.id===OPEN.id);
  if (!u) return;
  try {
    await fetch('/api/steer', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ run: u.events_run||u.run, unit: u.id, action, msg }) });
  } catch(e){}
  await fillDrawer();
}
async function steerSend(){
  const box = document.getElementById('steertext');
  const msg = (box ? box.value : '').trim();
  if (!msg) return;
  if (box) box.value = '';
  await steerPost('send', msg);
}
async function steerAct(action){ await steerPost(action, ''); }

function waterfall(ev, u){
  if (!ev.length) return '<span class="empty">no structured events for this unit yet</span>';
  const t0 = ev[0].ts, tEnd = Math.max(u.finished_at || Date.now()/1000, ev[ev.length-1].ts + 1);
  const span = Math.max(tEnd - t0, 10);
  const pct = t => Math.max(0, Math.min(100, (t - t0)/span*100));
  let rows = '';
  ev.forEach((e,i) => {
    const next = (i+1 < ev.length) ? ev[i+1].ts : tEnd;
    const durS = Math.max(0, next - e.ts);
    let name = '', col = '#5b6577', wide = false;
    if (e.event==='agent_started'){ name = (e.role==='auditor'?'invoke auditor':'invoke worker')+' / '+(e.model||''); col = e.role==='auditor'?'#bc8cff':'#58a6ff'; wide = true; }
    else if (e.event==='attempt_started'){ name = '-- attempt '+e.attempt+' --'; col = '#8b96a8'; wide = true; }
    else if (e.event==='tool_call'){ name = (e.role==='auditor'?'audit / ':'')+e.tool+(e.arg?' / '+e.arg.split(/[\\\\/]/).pop():''); col = TOOLC[e.role]||'#76e3ea'; }
    else if (e.event==='verify_finished'){ name = 'verify -> '+e.outcome; col = e.outcome==='pass'?C.succeeded:C.failed; }
    else if (e.event==='audit_verdict'){ name = 'AUDIT: '+String(e.verdict).toUpperCase(); col = e.verdict==='pass'?C.succeeded:C.failed; wide = true; }
    else if (e.event==='attempt_finished'){ name = 'attempt '+e.attempt+' -> '+e.outcome; col = e.outcome==='pass'?C.succeeded:C.failed; wide = true; }
    else if (e.event==='unit_started'){ name = 'unit scheduled'; col = '#58a6ff'; wide = true; }
    else if (e.event==='unit_finished'){ name = 'unit '+e.status; col = C[e.status]||'#5b6577'; wide = true; }
    else if (e.event==='steering_sent'){ name = 'steer sent ['+e.id+'] '+(e.msg||''); col = '#ff9bce'; wide = true; }
    else if (e.event==='steering_delivered'){ name = 'steer ['+e.id+'] injected into prompt'; col = '#ff9bce'; }
    else if (e.event==='steering_acked'){ name = 'steer ['+e.id+'] acknowledged by agent'; col = C.succeeded; }
    else if (e.event==='steering_hold'){ name = 'operator hold (pauses at next boundary)'; col = '#ff9bce'; wide = true; }
    else if (e.event==='steering_released'){ name = 'operator released / resuming'; col = '#ff9bce'; wide = true; }
    else return;
    rows += `<div class="wfrow"><div class="lbl"><span class="sq" style="background:${col}"></span>${esc(name)}</div>
      <div class="track"><i style="left:${pct(e.ts)}%;width:${Math.max(0.4, durS/span*100)}%;background:${col};opacity:${wide?0.55:0.95}"></i></div>
      <div class="dur">${fmtClock(e.ts)}</div></div>`;
  });
  return rows;
}

function render(){
  renderHeader();
  if (TAB==='timeline') renderTimeline();
  else if (TAB==='graph') renderGraph();
  else if (TAB==='units') renderUnits();
  else renderFeeds();
}
async function refresh(){
  try {
    const r = await fetch('/api/state'); S = await r.json();
    render();
    if (OPEN) await fillDrawer();
  } catch(e){}
}
refresh();
setInterval(refresh, 2500);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    data: Data = None  # type: ignore[assignment]

    def __init__(self, *args, data: Data, **kwargs):
        self.data = data
        super().__init__(*args, **kwargs)

    def log_message(self, *a):  # silence request spam
        pass

    def _json(self, obj: dict):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        q = parse_qs(parsed.query)
        if parsed.path == "/api/state":
            self._json(self.data.collect_state())
        elif parsed.path == "/api/log":
            uid = (q.get("unit") or [""])[0]
            kind = (q.get("kind") or ["agent"])[0]
            self._json({"text": _read_tail(self.data.unit_log_path(uid, kind), 120000)})
        elif parsed.path == "/api/events":
            run = (q.get("run") or [""])[0]
            uid = (q.get("unit") or [""])[0]
            self._json({"events": self.data.unit_events(run, uid)})
        elif parsed.path == "/api/steering":
            run = (q.get("run") or [""])[0]
            uid = (q.get("unit") or [""])[0]
            self._json(self.data.steering_state(run, uid))
        else:
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/steer":
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._json({"ok": False, "error": "bad request body"})
            return
        self._json(self.data.steer(
            str(payload.get("run", "")), str(payload.get("unit", "")),
            str(payload.get("action", "send")), str(payload.get("msg", ""))))


def serve(warden_dir: Path, project_root: Path, port: int) -> None:
    data = Data(warden_dir, project_root)
    handler = partial(Handler, data=data)
    print(f"Warden dashboard on http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()


def is_listening(port: int) -> bool:
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def ensure_running(warden_dir: Path, project_root: Path, port: int, open_browser: bool = True) -> None:
    """Start the dashboard as a detached process if nothing is listening,
    then open the browser once."""
    import os
    import subprocess as sp
    import sys
    import time
    import webbrowser

    if not is_listening(port):
        flags = 0
        if os.name == "nt":
            flags = sp.CREATE_NEW_PROCESS_GROUP | sp.CREATE_NO_WINDOW
        sp.Popen(
            [sys.executable, "-m", "warden.dashboard",
             "--dir", str(warden_dir), "--repo", str(project_root), "--port", str(port)],
            stdout=sp.DEVNULL, stderr=sp.DEVNULL, creationflags=flags,
            cwd=str(project_root),
        )
        time.sleep(1.5)
    if open_browser:
        try:
            webbrowser.open(f"http://localhost:{port}")
        except Exception:
            pass


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--port", type=int, default=8999)
    a = ap.parse_args()
    serve(Path(a.dir), Path(a.repo), a.port)
