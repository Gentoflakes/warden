# Research: steering a running agent without stopping it

Date: 2026-07-20. Question under study: operators of long-running coding
agents have exactly two controls today, kill or wait. Is a third control
(inject input mid-run and bring the agent back into line of sight) feasible,
who has tried, and what scope should Warden ship?

## 1. The pain is documented, not hypothetical

- Claude Code issue [#30492](https://github.com/anthropics/claude-code/issues/30492)
  asks for precisely this: "a non-destructive steering channel... Messages
  typed during processing are queued and delivered at the next turn boundary,
  by which point Claude may have completed significant work in the wrong
  direction. The existing interrupt mechanism (Escape) is destructive." The
  requested options today: wait (wasted work), Escape (lost work), or hope
  the queued message is interpreted at the next boundary.
- Practitioner writeups in 2026 converge on the same diagnosis: products
  conflate cancellation with correction, so every redirect becomes a restart
  that discards accumulated context (file reads, error traces, derived
  conclusions) and pays the token cost again. One UX study of a production
  agent found a 0.4 percent stop-button click rate and read it as an
  aversion signal: users sit quietly watching an agent be wrong because
  interrupting is more expensive than waiting.
- The architectural consensus from teams that shipped real steering
  (Copilot agent-mode steering notes, Codex-style editors): you need a
  persistent channel, an explicit in-flight run identity, and a server-side
  place where steering lands so the agent picks it up between actions. An
  inbox the agent polls at safe points, not a race against cancellation.

## 2. Who supports what today

| System | Mid-run input | Nature | Limit |
|---|---|---|---|
| Claude Code (interactive) | queued messages | delivered at next turn boundary | interactive TUI only; queue timing unreliable per #26388 |
| Claude Code (headless stream-json) | yes, NDJSON user messages on stdin | true bidirectional | mid-turn messages not persisted to session history (bug #41230); per-vendor protocol |
| Claude Code hooks | yes | `additionalContext` injected as a system reminder at the hook point | Claude Code only |
| Codex CLI | `Op::Interrupt` exists in the protocol; `codex exec` is one-shot | app-server / proto mode | no steering in exec mode; protocol marked experimental |
| Cursor CLI | ACP `session/prompt` on a live session | JSON-RPC over stdio | ACP client mode, not `--print` mode used for orchestration |
| LangGraph | `interrupt()` + `Command(resume=...)` | pause-based human-in-the-loop | agent stops and waits; not steering while it works |
| A2A protocol | `input-required` state | agent-initiated pause | the agent asks; the operator cannot inject unprompted |
| OpenHands | `send_message` while running | event queue | framework-internal, not orchestrator-level |
| Session managers (Conductor, Claude Squad, vibe-kanban, Sculptor) | none | kill or wait | monitoring UIs; no input channel to a running headless agent |
| Multi-agent orchestrators (headless, manifest-driven) | none found | kill or wait | this is the gap |

One commercial system (SynthOrg) documents project-level "mid-flight
steering" directives with hint/redirect semantics adopted at turn
boundaries, which validates the pattern, but it is a closed SaaS for its own
agent loops, not an orchestrator for third-party coding CLIs.

Conclusion: interactive front-ends are converging on queued follow-ups;
NO runner-agnostic orchestrator lets an operator steer a specific unit of a
running wave. The primitives exist (hooks, prompt contracts, attempt
boundaries) but nobody composed them.

## 3. Why an orchestrator is actually the RIGHT place for steering

- The orchestrator owns the attempt loop, so it has natural, guaranteed
  injection points that a chat UI does not: every verify/audit boundary is a
  place where the engine already rebuilds the prompt.
- The orchestrator knows the contract (goal, scope, gates), so a steering
  message can be framed as a first-class amendment ("overrides the goal
  where they conflict") instead of a chat message fighting for attention.
- The dashboard already shows WHERE an agent is going wrong (live tool
  calls, per-unit traces). Observability without a control channel is a
  window you can see through but not open; steering closes the
  observe-decide-act loop.
- Audit compatibility: because the gate judges the final diff against goal
  plus steering, mid-run input does not weaken the trust model. A steered
  unit still has to survive the same fail-closed audit.

## 4. What Warden ships (`warden steer`)

Three delivery tiers, honest about their guarantees:

1. **Inbox contract, every runner.** Each edit unit gets an append-only
   steering ledger and a rendered inbox file. The worker prompt contracts
   the agent to check the inbox at safe points (after each major step,
   before every commit) and to acknowledge applied instructions in an ack
   file. This is the same mechanism the 2026 steering literature calls
   "soft-interrupt tokens": the agent polls for input at points where
   redirection is cheap.
2. **Hook injection, runner-native.** Claude Code's PreToolUse hook can
   return `additionalContext`, which Claude reads as a system reminder at
   the point where the hook fired. Warden exports the inbox path into every
   worker process (`WARDEN_STEERING_INBOX`); the shipped hook injects each
   pending message exactly once, on the next tool call. Deterministic
   mid-attempt delivery with zero protocol coupling.
3. **Boundary injection, guaranteed.** At every attempt boundary the engine
   drains undelivered messages into the next prompt as a mandatory operator
   block. Worst-case delivery latency is one attempt, even for an agent
   that ignores the contract entirely.

Plus **hold/release**: pause a unit at its next safe boundary (or before it
starts) without killing the process, losing the worktree, or burning an
attempt; release resumes exactly where it paused. This is the non-destructive
half of the Escape key.

Every message is tracked sent -> delivered -> acked in the ledger, surfaced
in the dashboard drawer (compose box, per-message status chips, hold/release
button) and on the event waterfall (steer sent / injected / acknowledged),
and available from the CLI (`warden steer <unit> "msg" | --hold | --release
| --list | --all`).

## 5. What was deliberately NOT built

- **Bidirectional stream-json sessions per runner.** Claude Code's stdin
  protocol loses mid-turn messages from session history (issue #41230),
  Codex's protocol mode is marked experimental, and Cursor's ACP is a
  different execution mode than the headless print mode orchestration uses.
  Holding long-lived protocol sessions per unit trades a simple, resumable
  engine for per-vendor protocol churn, for a latency win the hook tier
  already delivers on the runner where it matters most. Revisit when the
  protocols stabilize; the ledger/inbox design is transport-agnostic, so a
  streaming tier can slot in as delivery tier 0 later.
- **Hard mid-attempt interrupts (kill and re-prompt with partial context).**
  That is the destructive semantics steering exists to avoid; hold/release
  plus boundary injection covers the "stop NOW" case without losing work.
- **Steering explore units.** They are read-only and short; the cost of a
  restart is negligible.

## 6. Sequencing note

This lands as the third pillar of the positioning: pre-merge gate
(`warden run` / `warden verify`), runtime watch (Sentinel, roadmap), and now
mid-run control. Gate, watch, steer: observe-decide-act, closed.
