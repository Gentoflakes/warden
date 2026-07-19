# Warden

[![CI](https://github.com/Gentoflakes/warden/actions/workflows/ci.yml/badge.svg)](https://github.com/Gentoflakes/warden/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Zero runtime deps](https://img.shields.io/badge/runtime%20deps-0-brightgreen.svg)](pyproject.toml)

**Audit-gated orchestration for parallel coding agents.**

> Every tool helps you run ten agents. Warden tells you which of the ten
> branches you can actually merge.

Spawning five coding agents is easy now; every tool does it. Knowing which of
the five branches you can actually merge is the part nobody solved. Warden
runs each unit of work as an isolated agent in its own git worktree, then
makes every result pass two independent gates before it counts:

1. **Deterministic verify commands** you declare per unit (tests, checks,
   builds) run in the unit's worktree.
2. **An independent audit agent** with fresh context diffs the branch against
   its fork point and interrogates it: scope violations, weakened validation,
   symptom patches, broken interfaces. Its verdict is structural
   (`AUDIT: PASS` / `AUDIT: FAIL`) and fail-closed: no verdict means fail.

A wave only reports green when every unit survived both gates. Warden never
auto-merges; it hands you audited branches and keeps integration a human
decision.

The same gate also works on branches Warden did not produce: point
`warden verify` at any agent branch from any tool and get an evidence-backed
verdict with CI exit codes.

![Live wave on the Warden dashboard](docs/assets/warden-dashboard-live.gif)

**[Watch the 105-second product video](https://gentoflakes.github.io/warden/assets/warden-product-video.mp4)**
(plays in the browser; also attached to the [latest release](https://github.com/Gentoflakes/warden/releases/latest)).

## 60-second tour, no API key

```bash
pip install -e .        # from a clone; PyPI package: agent-warden
warden demo
```

The demo creates a sandbox repo and runs a real 4-unit wave with a
deterministic mock agent: two units run in parallel, one ships a broken first
draft that the verify gate catches and feeds back, one gets rejected by the
auditor and fixed on retry, and a final unit waits on all three. The live
dashboard opens in your browser while it runs.

## The audit gate, standalone: `warden verify`

You do not have to adopt waves or manifests to get value out of Warden. If an
agent (any agent: Claude Code, a Conductor/Claude Squad workspace, a Cursor
background agent, a coworker) left you a branch, Warden will tell you whether
to trust it:

```bash
warden verify agent/payment-retry --check "pytest -q" --goal @ticket.md
```

What happens, in order:

1. **Fork point** is computed (`merge-base` with your base ref), so only the
   branch's own commits are under audit.
2. **Clean room**: a fresh detached worktree at the branch tip. The agent's
   own working directory and its claims of "all tests pass" are never
   trusted; everything is re-derived.
3. **Deterministic gates**: every `--check` command re-runs in the clean room.
4. **Claim-vs-reality**: commit messages are treated as claims. The audit
   agent cross-checks each claim against the actual diff and flags anything
   the diff does not support.
5. **Independent audit**: a fresh-context agent applies the same fail-closed
   rules waves use (scope, weakened validation, symptom patches, interface
   breaks) and must produce a structural `AUDIT: PASS` / `AUDIT: FAIL`.

Exit codes are CI-ready: 0 pass, 1 fail (gate or verdict), 2 audit
infrastructure failure, which is never treated as a pass. `--json` gives a
machine-readable report.

## Steer a running agent without stopping it: `warden steer`

Once an agent is launched, every tool gives you exactly two options: kill it
(losing the context it built) or wait for it to finish going the wrong way.
Interactive UIs queue your typed messages for the next turn; headless
orchestrators have nothing at all. Warden adds the third option:

```bash
# the agent keeps working; your instruction reaches it mid-run
warden steer csrf_hardening "prefer the v2 client in src/lib/http.py; the retry helper is being deleted" --manifest auth-wave

# pause a unit at its next safe boundary (worktree, branch, attempts survive)
warden steer csrf_hardening --hold --manifest auth-wave
warden steer csrf_hardening --release --manifest auth-wave

# same controls live in the dashboard's unit drawer
```

Delivery is layered, so it degrades gracefully instead of failing silently:

1. **Inbox contract (every runner)**: workers are contracted to check a
   per-unit steering inbox at safe points (after each major step, before
   every commit) and to acknowledge what they applied.
2. **Hook injection (runner-native)**: for CLIs with hook systems, a shipped
   hook ([`integrations/`](integrations/)) injects pending steering into the
   conversation on the very next tool call. Claude Code is wired today.
3. **Boundary injection (guaranteed)**: at every attempt boundary the engine
   drains undelivered messages straight into the next prompt. Even an agent
   that never polls receives steering at its next gate.

Every message is tracked sent -> delivered -> acknowledged in a per-unit
ledger, visible in the dashboard drawer and on the event waterfall, so you
know whether the agent actually saw your correction. Instructions override
the original goal where they conflict, and the audit gate still judges the
final diff, so steering never becomes a backdoor around the contract.

![Steering a running unit: message acknowledged mid-run, visible on the event waterfall](docs/assets/dashboard-steering.png)

## The pipeline

```mermaid
flowchart LR
    A["grill-me<br/>interview"] --> B["to-spec<br/>PRD"]
    B --> C["to-tickets<br/>ticket DAG"]
    C --> D["warden plan<br/>read-only compiler agent"]
    D --> E["manifest.json<br/>+ lint"]
    E --> F["warden run"]
    subgraph per unit
        F --> G["worktree + branch"]
        G --> H["worker agent"]
        H --> I["verify commands"]
        I --> J["audit agent"]
        J -->|FAIL: evidence fed back| H
    end
    J -->|PASS| K["audited branch<br/>you integrate"]
```

Planning is human-in-the-loop and borrowed from the best available practice:
Matt Pocock's `grill-me`, `to-spec`, and `to-tickets` skills are vendored in
[`skills/`](skills/) with attribution. `warden plan` compiles their output
(or any spec) into a manifest using a read-only agent that explores your repo
to ground every unit in real files, then lints the result before you ever
spend a token on execution.

## The manifest

A wave is a JSON DAG of units. Each unit is a self-contained goal with a
declared file scope, dependencies, and gates:

```json
{
  "name": "auth-hardening",
  "base_branch": "main",
  "default_model": "opus thinking high",
  "audit_model": "composer 2.5 fast",
  "max_parallel": 3,
  "publish": "pr",
  "pr_base": "main",
  "units": [
    {
      "id": "rate_limit_login",
      "mode": "edit",
      "touches": ["src/auth/login.py", "tests/test_login_rate_limit.py"],
      "verify": ["pytest tests/test_login_rate_limit.py -q"],
      "goal": "POST /login has no rate limiting (src/auth/login.py:41-88). Add a sliding-window limiter using the existing RateLimiter in src/lib/ratelimit.py; 5 attempts per minute per IP; return 429 with Retry-After. Do NOT touch src/auth/session.py, a sibling unit owns it."
    },
    {
      "id": "session_rotation",
      "mode": "edit",
      "depends_on": [],
      "touches": ["src/auth/session.py", "tests/test_session.py"],
      "verify": ["pytest tests/test_session.py -q"],
      "goal": "Session ids are not rotated after privilege elevation (src/auth/session.py:120). Rotate on every auth level change; end state: test_session.py::test_rotation_on_elevation passes."
    }
  ]
}
```

`warden lint` checks it against rules earned in production waves, before any
agent burns tokens:

- every path a verify command references must be in `touches` (otherwise the
  worker creates it and then fails audit for scope violation)
- wave-wide gates on parallel units are flagged (they can only pass after ALL
  siblings land and will fail a unit that did its own job perfectly)
- goals too thin for a zero-context worker are rejected
- undeclared `touches` overlap, dependency cycles, unknown ids

## Scheduling and state

- Units run as soon as their `depends_on` are green, up to `max_parallel`.
- Two units whose `touches` intersect never run concurrently (or opt into
  line-disjoint parallelism with `serialize_touches: false`).
- State is resumable: re-running a wave skips green units and resumes workers
  into their existing worktrees, so committed work survives crashes and
  Ctrl+C. Failed units reset individually: `warden reset --unit <id>`.
- Transient infra errors (rate limits, dead sockets) retry with backoff and
  never burn a unit's work attempts. Audit-infrastructure failures are
  reported as orchestrator problems, never fed to workers as code findings.

## Observability

Everything the engine does emits to an append-only JSONL event stream
(OpenTelemetry GenAI vocabulary), which feeds a zero-dependency local
dashboard: a gantt timeline with dependency arrows, a live agent graph
showing the current tool per agent, per-unit drill-down with commits, the
full event waterfall, and live log tails.

The timeline mid-wave: two units already audited green, `csrf_hardening` on
attempt 2 because the auditor rejected attempt 1, the integration gate
queued on its three dependencies:

![Timeline](docs/assets/dashboard-timeline.png)

The agent graph, live, with the auditor's current tool call under the unit:

![Agent graph](docs/assets/dashboard-agent-graph.png)

And the per-unit trace, which is the whole point of Warden in one screen:
attempt 1, verify pass, `AUDIT: FAIL`, the finding fed back, attempt 2,
`AUDIT: PASS`, unit green. Nothing became "succeeded" by claiming to be:

![Audit drawer: FAIL, evidence fed back, retry, PASS](docs/assets/dashboard-audit-drawer.png)

## Runners: bring your own agent

The same manifest runs on any supported agent CLI. Warden auto-detects what
is installed, or you pin one in `.warden/config.json`:

| Runner | CLI | Models | Notes |
|---|---|---|---|
| `claude` | Claude Code | opus, sonnet, haiku families | stream-json events |
| `cursor` | cursor-agent | live list via `cursor-agent models` | stream-json events |
| `codex` | Codex CLI | gpt codex families | JSONL events |
| `opencode` | OpenCode | live list, any provider, local models | text streaming |
| `mock` | none | none | deterministic, for demo and tests |

Model names are resolved fuzzily against the runner's live model list and
fail closed on ambiguity before any agent starts:

```text
$ warden models grok high
cursor-grok-4.5-high

$ warden models claude
Ambiguous or unknown: 'claude'
  claude-opus-4-8-thinking-high
  claude-sonnet-5-thinking-high
  ...
```

So `"default_model": "opus thinking high"` in a manifest just works, and a
typo stops the wave at t=0 instead of failing an agent at t=20min.

## CLI

| Command | What it does |
|---|---|
| `warden init` | create `.warden/config.json`, detect installed runners |
| `warden plan` | compile a spec/tickets into a lintable manifest (read-only agent) |
| `warden lint` | check a manifest against lesson-derived rules |
| `warden run` | launch or resume a wave (opens the dashboard) |
| `warden verify` | audit ANY agent branch: clean-room checks + independent verdict, CI exit codes |
| `warden steer` | send instructions to a running unit mid-run; hold/release at safe boundaries |
| `warden status` | unit states for a wave |
| `warden reset` | reset failed units (or all) to pending |
| `warden clean` | remove a wave's worktrees |
| `warden models` | list models or resolve a fuzzy name |
| `warden dash` | serve the dashboard in the foreground |
| `warden demo` | full wave in a sandbox with the mock runner |

## Configuration

`.warden/config.json` in your repo:

| Key | Default | Meaning |
|---|---|---|
| `runner` | `auto` | `claude`, `codex`, `cursor`, `opencode`, `mock`, or auto-detect |
| `default_model` | runner default | fuzzy-resolved worker model |
| `audit_model` | `default_model` | cheap fast model for read-only audits |
| `audit_runner` | `runner` | audit with a different vendor than the workers |
| `rules_files` | `[]` | repo docs injected into every worker prompt (your practices, your lessons ledger) |
| `worktree_root` | `~/.warden/worktrees/<repo>` | kept outside the repo on purpose |
| `dashboard_port` | `8999` | |
| `model_aliases` | `{}` | your shorthand to exact slugs, checked before fuzzy matching |
| `runner_args` | `{}` | extra CLI flags per runner |

## What makes Warden different

Everything else in this space lives on one of two sides of a gap:

- **Session managers** (Conductor, Claude Squad, Emdash, Sculptor, vibe-kanban,
  Claude Code's own `--worktrees`) solve *running* agents in parallel:
  worktrees, tabs, a UI to watch. When an agent announces "done, all tests
  pass", they take its word for it. None of them re-verify the claim, none of
  them audit the diff, and the burden of reviewing N branches is exactly
  where it was before: on you.
- **AI code reviewers** (CodeRabbit, Bugbot, Greptile) audit diffs, but only
  as PR comments, late in the loop, with no contract to check against: they
  do not know what the agent was *supposed* to do, what files it was allowed
  to touch, or which checks define done. They advise; nothing is gated.

Warden is the gate between those two sides, and it is built from parts the
others do not have:

| | Session managers | AI PR reviewers | Plain CI | Warden |
|---|---|---|---|---|
| Parallel isolation (worktrees, branch per unit) | yes | - | - | yes |
| Conflict-aware scheduling from declared file scopes | - | - | - | yes |
| Re-runs checks in a clean room (never trusts "tests pass") | - | - | yes | yes |
| Knows the goal + allowed scope, audits against them | - | - | - | yes |
| Independent fresh-context audit with a fail-closed verdict | - | advisory comments | - | yes, gating |
| Rejection evidence fed back into an automatic retry | - | - | - | yes |
| Claim-vs-reality check of commit messages against the diff | - | - | - | yes |
| Steer a running agent mid-task (no kill, no wait) | kill or wait | n/a | n/a | yes, with delivery ledger |
| Works with any agent CLI, audits can use a different vendor | single-vendor mostly | n/a | n/a | yes |
| Replayable decision trail (JSONL, OTel GenAI-shaped) | partial | - | logs | yes |

The one-line version: **other tools help you run ten agents; Warden is the
reason you can merge what they produce without reading every line yourself.**
And because the gate is a standalone command (`warden verify`), you can keep
your current spawning tool and still get the trust layer.

See [docs/research/missing-piece-research.md](docs/research/missing-piece-research.md)
for the market research behind this positioning (who solved what, and where
the gap is).

## Roadmap

1. **GitHub Action**: the `warden verify` verdict as a PR check with a single
   structured comment.
2. **`warden watch` (Sentinel)**: detection and response for running waves:
   contract-aware rules over the existing event stream (credential-path
   reads, pipe-to-shell, undeclared remotes, live scope violations), a
   kill switch, and branch quarantine. Research:
   [docs/research/agentic-security-research.md](docs/research/agentic-security-research.md).
3. **`warden digest`**: the morning review for overnight waves: rank every
   pending agent branch by risk, predict pairwise merge conflicts, propose a
   merge order.
4. **Provenance trailers**: Assisted-by and audit-verdict trailers on
   verified merges (EU AI Act / SOC2 evidence chain for free).

## Project layout

```
warden/            the engine (config, manifest, state, engine, planner,
                   verify, steering, dashboard, events, gitutil, models,
                   prompts, cli)
warden/runners/    one adapter per agent CLI + the mock
integrations/      runner-native hook packs (Claude Code steering hook)
skills/            planning skills (vendored, MIT) + warden doctrine skills
examples/          annotated real-world manifest
docs/              getting-started, how-it-works, research, assets
tests/             45 tests incl. end-to-end mock waves in a temp git repo
```

Docs: [getting started](docs/getting-started.md) |
[how it works](docs/how-it-works.md) |
[skills pack](skills/README.md) |
[contributing](CONTRIBUTING.md)

## Contributing

PRs welcome; read [CONTRIBUTING.md](CONTRIBUTING.md) first. The two
non-negotiables: zero runtime dependencies, and every new rule or guard must
name the failure mode it prevents.

## License

MIT. Vendored skills in `skills/` are MIT, Copyright (c) 2026 Matt Pocock
(see `skills/LICENSE-mattpocock-skills`).
