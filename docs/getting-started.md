# Getting started

## Install

```bash
git clone <this repo> && cd warden
pip install -e .
warden --version
```

Requirements: Python 3.10+, git 2.30+, and at least one agent CLI on PATH
(none needed for `warden demo`):

| Agent | Install |
|---|---|
| Claude Code | `npm install -g @anthropic-ai/claude-code` |
| Cursor CLI | `curl https://cursor.com/install -fsS \| bash` |
| Codex CLI | `npm install -g @openai/codex` |
| OpenCode | `npm install -g opencode-ai` |

## 1. Try the demo (no API key)

```bash
warden demo
```

Watch the dashboard: parallel units, a verify-gate failure being fed back, an
audit rejection being fixed, a dependent unit waiting for its parents.

## 2. Initialize your repo

```bash
cd your-project
warden init
```

Edit `.warden/config.json`:

```json
{
  "runner": "cursor",
  "default_model": "opus thinking high",
  "audit_model": "composer 2.5",
  "rules_files": ["docs/engineering-practices.md", "LESSONS.md"],
  "model_aliases": { "cheap": "composer-2.5" }
}
```

`rules_files` is the highest-leverage setting: every worker gets those docs
injected as non-negotiable rules. Point it at your practices doc and your
lessons ledger (see `skills/warden-lessons-ledger/SKILL.md`).

Check model resolution before you rely on it:

```bash
warden models                 # list what your runner offers
warden models opus thinking   # see what a fuzzy name resolves to
```

## 3. Plan a wave

Option A, the full pipeline (recommended for features): use the vendored
skills in your IDE agent. Run `/grill-me` on your idea, then `/to-spec`, then
`/to-tickets`. Then compile:

```bash
warden plan --spec docs/specs/my-feature.md --tickets .scratch/my-feature/issues
```

Option B, direct: describe the work and let the compiler agent explore the
repo and draft the manifest:

```bash
warden plan --prompt "Add rate limiting to every public POST endpoint; \
  the RateLimiter helper in src/lib/ratelimit.py already exists" --name rate-limits
```

Option C, by hand: write `.warden/<name>.manifest.json` yourself. Read
`skills/warden-manifest-authoring/SKILL.md` first; it is short and every rule
in it was paid for.

Whatever the source, lint it and READ IT:

```bash
warden lint --manifest rate-limits
```

The plan compiler is a read-only agent and Warden never launches a wave you
have not seen: `warden run` re-lints and shows you the launch plan first.

## 4. Run and watch

```bash
warden run --manifest rate-limits
```

The dashboard opens at `localhost:8999`. While the wave runs:

- **Timeline** shows bars per unit with dependency arrows and a live cursor.
- **Agent graph** shows what tool each agent is using right now.
- **Units** cards drill into goals, commits, event waterfall, live logs.

If a unit fails, read its log and worktree, sharpen its goal in the manifest
(bake in the diagnosis and the rejected fix shape), then:

```bash
warden reset --manifest rate-limits --unit the_failed_unit
warden run --manifest rate-limits     # resumes; green units are skipped
```

## 5. Review and integrate

Start the morning with the digest, not the diffs:

```bash
warden digest --manifest rate-limits
```

Every branch gets an evidence-cited risk score and a band (merge-ready /
focused review / deep review), pairwise conflicts are predicted before any
merge, and a dependency-aware merge order is proposed. Spend your review
time on the deep-review branches; the digest tells you exactly what to look
at on each.

Then build the train:

```bash
warden integrate --manifest rate-limits --check "pytest -q"
```

This assembles `warden/rate-limits/integration` off base, merging branches
in digest order and re-running every merged unit's gates after each step,
so semantic conflicts (branches green alone, broken together) stop the
train instead of reaching main. You review and merge ONE branch. Warden
never pushes to base itself. With `"publish": "pr"` in the manifest, each
unit also opens its own PR.

## 6. Clean up

```bash
warden clean --manifest rate-limits   # removes the wave's worktrees
git branch --list 'warden/rate-limits/*'   # delete branches when merged
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `No coding-agent CLI found` | install one of the CLIs above, or set `"runner": "mock"` to explore |
| Unit fails instantly with launch error | the runner binary is not on PATH for the Warden process; check `warden init` detection output |
| `Cannot confidently resolve model` | run `warden models <your words>`, pick a slug or add a `model_aliases` entry |
| Audit fails with `audit infrastructure failure` | the AUDITOR could not run (auth, model name); fix config, `warden reset --unit`, re-run; workers were not blamed |
| Wave interrupted (Ctrl+C, crash) | just `warden run` again; state resumes, committed work survives |
| Dashboard shows stale `running` units after a kill | the next `warden run` patches phantom running states to failed |
