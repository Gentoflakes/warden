# How Warden works

This is the deeper tour: the exact lifecycle of a unit, the audit contract,
scheduling semantics, the event stream, and the failure-handling rules. It
assumes you read the README.

## Unit lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: deps green + no touches conflict + slot free
    pending --> blocked: a dependency failed
    running --> verify: worker finished attempt
    verify --> audit: verify passed (edit units)
    verify --> running: verify failed, attempts left (evidence fed back)
    audit --> succeeded: AUDIT PASS
    audit --> running: AUDIT FAIL, attempts left (findings fed back)
    verify --> failed: attempts exhausted
    audit --> failed: attempts exhausted or audit infra error
    running --> failed: worker error (non-transient)
    succeeded --> [*]
    failed --> [*]
    blocked --> [*]
```

Each `edit` unit gets its own branch `warden/<wave>/<unit>` and its own git
worktree under `~/.warden/worktrees/<repo>/`. Worktrees live outside the repo
on purpose: in-repo worktrees confuse recursive tooling, inherit gitignore
surprises, and slow `git status` to a crawl. `explore` units run read-only in
the repo itself and produce analysis, not commits.

The fork commit of the branch is recorded as `base_commit` in the state file.
That commit, not a branch name, is what the auditor diffs against; the
integration branch advancing mid-wave never invalidates a unit's audit.

## Retry semantics: three failure classes, three behaviors

| Class | Example | Behavior |
|---|---|---|
| Transient infra | rate limit, dead socket, CLI launch failure | retried with backoff, does NOT burn an attempt |
| Gate failure | verify command exits non-zero, audit FAIL | evidence appended to the worker's next attempt; burns an attempt |
| Audit infra | auditor cannot run at all | unit fails with an orchestrator-problem error; workers never see it |

The distinction exists because feeding infrastructure noise to a worker as if
it were a code defect sends it chasing ghosts, and burning attempts on rate
limits starves real work.

Because agent CLI sessions are stateless across launches, a retry prompt is
the ORIGINAL goal plus the gate evidence in one message, so the worker never
starts a fix attempt without the full context of what it was building.

## The audit contract

The auditor is a separate agent invocation with fresh context and (usually) a
cheaper model. It receives the unit goal, the declared scope, and the fork
commit, and must run the diff itself. The procedure it is bound to:

1. **Diff audit**: `git diff <fork>..HEAD`; every required addition/deletion
   in the goal actually happened (grep for symbols that must be GONE and ones
   that must EXIST).
2. **Scope audit**: every changed file is inside the declared scope.
3. **No-touch audit**: sibling-owned seams are untouched.
4. **Fail-closed audit**: no weakened validation, no errors downgraded to
   warnings, no silent fallbacks, no hardcoded test-specific values.
5. **Symptom-patch audit** (automatic FAIL): string/regex matching on user or
   model text to steer decisions, case-specific conditionals in generic code,
   bolted-on alias tables, prompt text tuned to a test.
6. **Interface audit**: exported symbols with external callers keep
   compatible signatures (grep call sites).
7. **Quality audit**: no duplicate logic, narrating comments, unrelated churn.

The verdict must be a line that IS `AUDIT: PASS` or `AUDIT: FAIL` (markdown
decoration tolerated, quoted mentions ignored). Anything else is a fail. This
parser is deliberately paranoid; both of its rules exist because a prior
version recorded a wrong verdict in production.

Auditors run with shell access even though they are instructed read-only:
strict permission modes on several CLIs block `git diff`, and an auditor that
cannot diff is theater. The read-only discipline is enforced by prompt and
was never violated across hundreds of production audits; your worktree is
also a branch, so any hypothetical edit is visible and revertible.

## Scheduling

The engine ticks twice a second:

1. Harvest finished futures into the state file; emit `unit_finished`.
2. Mark units `blocked` whose dependency failed (they can never run).
3. Start at most ONE ready unit per tick (deps green, no `touches`
   intersection with running units, slot under `max_parallel`). One-per-tick
   plus per-runner spawn spacing prevents concurrent session boots from
   stampeding a runner's local backend, which has killed whole waves.

`serialize_touches: false` disables the intersection check for waves whose
units edit disjoint line ranges of shared files; the manifest linter then
reminds you to tell each unit to touch only its own rows.

## State and resumability

`<manifest>.state.json` sits next to the manifest and is atomically rewritten
on every transition. Re-running `warden run`:

- skips `succeeded` units entirely,
- reuses existing worktrees and branches (committed work survives),
- re-runs `pending`/`failed`-reset units from their current branch state.

If the orchestrator is killed, `running` states in the file are lies;
the next run makes those units pending again so they resume in their existing
worktrees while completed units remain skipped.

## The event stream

One append-only JSONL file per wave: `.warden/logs/<wave>.events.jsonl`.
Field names follow the OpenTelemetry GenAI vocabulary so an OTLP export is a
mapping, not a rewrite. Only decisions and structures are recorded (tool
names, compact args, verdicts, outcomes), never prompt or response bodies.

| event | emitted when |
|---|---|
| `unit_started` / `unit_finished` | scheduler picks up / records a unit |
| `agent_started` | a worker or auditor process launches (role, model, runner) |
| `attempt_started` / `attempt_finished` | per work attempt, with outcome |
| `tool_call` | the agent uses a tool (name + compact arg, e.g. a path) |
| `verify_finished` | deterministic gate result |
| `audit_verdict` | pass / fail / infra_error |
| `steering_sent` / `steering_delivered` / `steering_acked` | operator message lifecycle |
| `steering_hold` / `steering_released` | operator pause / resume |
| `integration_started` / `integration_step` / `integration_finished` | merge train progress (merged / conflict / semantic_break per unit) |

The dashboard is just a renderer over this stream plus the state files; you
can point anything else at the same files.

## Mid-run steering: the control channel

Each edit unit gets an append-only steering ledger under
`.warden/steering/<wave>/`, from which two agent-facing files are derived:
an inbox (`<unit>.inbox.md`, exactly the not-yet-acknowledged messages) and
an ack file the agent appends to. Three delivery tiers, weakest guarantee
first:

1. **Inbox contract**: the worker prompt names the inbox path and contracts
   the agent to check it after each major step and before every commit, and
   to acknowledge applied instructions as `[<id>] applied: <summary>`.
2. **Hook injection**: the engine exports `WARDEN_STEERING_INBOX` /
   `WARDEN_STEERING_ACK` into every worker process. On runners with hook
   systems, a shipped hook (Claude Code PreToolUse, `integrations/claude/`)
   injects each pending message once, as `additionalContext` on the next
   tool call. The hook is inert outside a wave and never exits non-zero, so
   steering can never break a worker.
3. **Boundary injection (the guarantee)**: at every attempt boundary the
   engine appends all undelivered messages to the next prompt as a mandatory
   operator block and marks them delivered. Maximum delivery latency is one
   attempt, independent of agent cooperation.

Acks are reconciled after every attempt: the engine parses the ack file,
folds new acknowledgments into the ledger, and emits `steering_acked`. The
drawer shows each message's status (sent / delivered / acked), so "did the
agent actually see my correction" has an observable answer.

**Hold/release** is the non-destructive pause: `warden steer <unit> --hold`
creates a hold marker; the scheduler will not start a held pending unit, and
a running unit pauses at its next attempt boundary (process finished, gates
recorded, nothing killed). `--release` resumes exactly there. Attempts,
worktree, and branch all survive.

Steering does not bypass the trust model: messages are recorded in the
ledger and event stream, injected instructions become part of the unit's
goal for audit purposes, and the audit gate still judges the final diff.

## `warden verify`: the gate without the wave

`verify_branch` reuses the audit machinery on an arbitrary branch:

1. Fork point = `merge-base(branch, --base)`, default base `HEAD`. A branch
   with no commits past the fork point is an error, not a pass.
2. A detached clean-room worktree is created at the branch tip (in a temp
   dir, removed afterwards). All `--check` commands re-run there; the branch
   author's environment and claims are irrelevant.
3. The audit prompt is the standalone variant of the wave auditor's rules
   plus one extra step: commit messages are treated as claims and
   cross-checked against `git diff fork..tip`. If `--goal` / `--touches` are
   given, the goal and scope audits apply exactly as in a wave; if not, the
   auditor derives intent from the commit claims and flags unrelated churn.
4. The verdict parser is the same fail-closed one waves use. No structural
   verdict means exit code 2 (infrastructure failure), never a pass.

This is the piece you can adopt without adopting anything else: keep
spawning agents with whatever tool you like, and put `warden verify` between
their branches and your merge button (locally or in CI via `--json` and the
exit code).

## `warden digest` and `warden integrate`: spending the review budget

A finished wave still ends in the industry's real bottleneck: human review
(the 2025 DORA data measured median review time up 441 percent under AI
adoption). Digest and integrate exist to compress exactly that step.

**Digest** builds one `BranchReport` per edit unit from ground truth the
orchestrator already holds:

- Event history: `audit_verdict` failures, `verify_finished` failures, and
  `steering_sent` counts per unit.
- State: attempts, final audit verdict, branch, and the frozen
  `base_commit` fork point.
- Git: `diff --numstat` for structural size (the strongest predictor of
  review effort in the published research), the commit list, and files
  changed OUTSIDE the unit's declared `touches` (a contract violation the
  reviewer must read first).
- Worktree: uncommitted changes mean work the branch does not contain.

Each signal adds points WITH its reason attached; the sum maps to a band:
below 25 is merge-ready, below 55 is focused review, otherwise deep review.
The bands are a review-budget allocation, not a judgment: research on 33k
agent PRs shows structural triage at a 20 percent budget intercepts about
69 percent of total review effort.

Conflict prediction runs `git merge-tree --write-tree` on every pair of
mergeable branches (no checkout, in-memory merge; requires git >= 2.38,
degrades to "unknown" below). The merge order is a topological sort of the
dependency DAG with ascending risk among peers, so a stopped train strands
as little verified work as possible.

**Integrate** executes that order on a disposable worktree holding
`warden/<wave>/integration`, branched from base:

1. `git merge --no-ff` the next branch. A textual conflict aborts the merge,
   names the conflicted files, and stops the train (the branch keeps every
   previously verified merge).
2. After EVERY merge, re-run the verify commands of every unit merged so
   far. This cumulative re-verification is the semantic-conflict net: two
   branches that are green alone and broken together (measured at 27.7
   percent conflict rates in large agent-PR studies) cannot pass it.
3. A semantic break is rolled back (`reset --hard HEAD~1`), so the
   integration branch is green at every commit it contains.
4. Optional `--check` commands run on the fully assembled train.

Only audited, succeeded units may board the train; passing a failed unit id
via `--order` is an error, not a warning. Warden still never pushes to or
merges into the base branch: the output is ONE branch whose every commit
carries re-verified gates, and the final merge stays a human decision.

## Publishing

`publish` in the manifest controls what workers do after their final commit:

- `none` (default): branches stay local; you integrate.
- `push`: workers push `warden/<wave>/<unit>` to origin.
- `pr`: workers push and open a PR against `pr_base` with `gh`.

Warden itself never merges. The coordination skill
(`skills/warden-coordination/SKILL.md`) documents the integration discipline:
merge audited branches in dependency order and re-run the suite on every
merge result, because two individually green branches can conflict
semantically with zero git conflicts.

## Security posture

- Workers run unattended with edit and shell permissions INSIDE a dedicated
  worktree of your repo, with your credentials. Treat a wave like CI with
  push access: review manifests before running, review branches before
  merging.
- Warden adds no network services except the localhost dashboard.
- Event stream and logs stay on disk in `.warden/`; nothing is uploaded.
