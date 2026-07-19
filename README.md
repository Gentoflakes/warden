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

![Live wave on the Warden dashboard](docs/assets/warden-dashboard-live.gif)

**[Watch the 105-second product video](docs/assets/warden-product-video.mp4)** for the full tour.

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

![Agent graph](docs/assets/dashboard-agent-graph.png)
![Units](docs/assets/dashboard-units.png)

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

Most tools in this space are session managers: they spawn agents in parallel
worktrees and give you a UI to watch. Warden's position is that **the
bottleneck is not spawning, it is trusting**. Concretely:

1. **Independent audit as a first-class gate.** Not self-review by the same
   context that wrote the code; a fresh agent, adversarial rules, structural
   verdict, fail-closed parsing. Audit failures carry file:line evidence back
   into the retry prompt.
2. **A linter that encodes operational scar tissue.** Every rule maps to a
   real production failure mode of multi-agent waves (scope-blind verify
   commands, wave-wide gates on mid-chain units, thin goals, undeclared
   overlap). Your manifest fails before your agents do.
3. **Declared file scope as the concurrency primitive.** Conflict-aware
   scheduling from `touches`, worktree isolation, and scope-violation audits
   mean parallel agents stop stepping on each other by construction instead
   of by luck.
4. **Runner-agnostic by contract.** The engine speaks a four-method runner
   interface; adapters own the vendor quirks. Your workflow is not welded to
   one vendor's CLI, and audits can run on a different vendor than workers.
5. **A paper trail.** Every decision (attempts, tool calls, verdicts,
   failures) is an event in a JSONL stream you can replay, export, or feed
   into anything OTel-shaped.

See [docs/research/missing-piece-research.md](docs/research/missing-piece-research.md)
for the market research behind these choices.

## Roadmap

The research above points at one wedge, and the next milestones build it out:

1. **`warden verify <branch>`**: the audit gate as a standalone command for
   ANY agent-produced branch (Claude Code, Conductor, Emdash, bare
   worktrees), no manifest adoption required: re-run declared checks in a
   clean worktree, diff against the fork point, structural verdict with
   evidence, CI exit codes.
2. **GitHub Action**: the verdict as a PR check with a single structured
   comment.
3. **`warden digest`**: the morning review for overnight waves: rank every
   pending agent branch by risk, predict pairwise merge conflicts, propose a
   merge order.
4. **Provenance trailers**: Assisted-by and audit-verdict trailers on
   verified merges (EU AI Act / SOC2 evidence chain for free).

## Project layout

```
warden/            the engine (config, manifest, state, engine, planner,
                   dashboard, events, gitutil, models, prompts, cli)
warden/runners/    one adapter per agent CLI + the mock
skills/            planning skills (vendored, MIT) + warden doctrine skills
examples/          annotated real-world manifest
docs/              getting-started, how-it-works, research, assets
tests/             30 tests incl. an end-to-end mock wave in a temp git repo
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
