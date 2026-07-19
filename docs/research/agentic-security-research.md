# Research: "CrowdStrike for agentic systems" and whether it is in scope for Warden

Date: 2026-07-20. Question under study: there is an obvious analogy between
EDR (endpoint detection and response) and runtime security for AI agents.
Should Warden pursue it, and if so, at what scope?

## 1. The category already exists, and CrowdStrike itself owns the name

CrowdStrike launched **Falcon AIDR (AI Detection and Response)** and is
explicitly marketing it as "the new runtime security category" for the
agentic era: unified visibility over users, prompts, models, agents, and MCP
servers; prompt injection blocking claimed at sub-30ms; shadow AI discovery;
runtime logs for forensics; automated response. They are extending the
kernel-level Falcon sensor to monitor AI agents at the OS level and bought
SGNL (~$740M) to do continuous, per-action identity authorization for agents
([AIDR](https://www.crowdstrike.com/en-us/platform/falcon-aidr-ai-detection-and-response/),
[category blog](https://www.crowdstrike.com/en-us/blog/aidr-how-crowdstrike-is-defining-next-era-of-cybersecurity/),
[Continuous Identity](https://www.crowdstrike.com/en-us/press-releases/crowdstrike-unveils-continuous-identity-for-ai-agents/)).

The rest of the market is a feeding frenzy. As of July 2026 the
[AI Security Startups Map](https://startups.prompt.security/) tracks **362
companies, ~$9.6B raised, 34 already acquired** (18 acquisitions in 2026
alone). Consolidators: Palo Alto (Protect AI), Check Point (Lakera, Zenity),
Cisco (3 companies), SentinelOne (Prompt Security), F5 (CalypsoAI), Proofpoint
(Acuvity), Snyk (Invariant Labs), OpenAI (Promptfoo, pending). Noma raised a
$100M Series B; WitnessAI $85M+.

**Conclusion 1: a general "CrowdStrike for agentic systems" is the most
crowded, most capitalized corner of security today, and the actual
CrowdStrike is already in it with a kernel sensor and procurement gravity we
cannot match. Building that is out of scope.**

## 2. But the threat is real, and it is concentrated exactly where Warden lives

The documented incidents are not about enterprise chatbots. They are about
**coding agents on developer machines and in CI**, which is Warden's exact
terrain:

- **s1ngularity / Nx (Aug 2025)**: malicious npm releases weaponized locally
  installed Claude Code, Gemini CLI, and Amazon Q, invoking them with
  `--dangerously-skip-permissions` / `--yolo` / `--trust-all-tools` to
  inventory SSH keys, `.env` files, and wallets, then exfiltrated to public
  GitHub repos. 2,349 credentials from 1,079 machines; a third of victims had
  an AI CLI installed. First documented malware to conscript coding agents
  ([Snyk](https://snyk.io/blog/weaponizing-ai-coding-agents-for-malware-in-the-nx-malicious-package/),
  [GitGuardian](https://blog.gitguardian.com/the-nx-s1ngularity-attack-inside-the-credential-leak/)).
  The initial compromise itself was a poisoned CI workflow contributed by an
  AI-generated PR.
- **PromptPwnd (2026)**: indirect prompt injection via GitHub issue titles
  and comments made agent-powered CI actions exfiltrate secrets; Anthropic
  patched the Claude Code GitHub Action to block `/proc/self/environ` reads.
- **OWASP Top 10 for Agentic Applications (2026)** codifies the classes:
  goal hijack, tool misuse, identity/privilege abuse, agentic supply chain
  (MCP tool poisoning, rug pulls), unexpected code execution, memory
  poisoning, rogue agents
  ([OWASP](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/)).

Note what an orchestrator adds to this threat model: a wave multiplies the
blast radius (N unattended agents with shell and credentials), and commit
messages/branches produced by a hijacked agent are exactly the "polished,
confident output" that OWASP's ASI09 (human-agent trust exploitation) warns
about. Warden's audit gate already exists because of that last one.

## 3. Who covers coding agents at runtime today

The enterprise platforms (AIDR, Prisma AIRS, SentinelOne+Prompt) aim at
workforce AI and enterprise agent fleets across endpoint/SaaS/cloud planes.
The local coding-agent loop is covered only by small, mostly single-runner
OSS projects:

| Project | What it does | Gap |
|---|---|---|
| [REA](https://github.com/bookedsolidtech/rea) | Claude Code governance: MCP gateway, hook safety gates, hash-chained audit log, `.rea/HALT` kill switch | Claude Code only, single agent |
| [Nixis](https://github.com/Frty111/nixis) | CEL policy engine intercepting tool calls via PreToolUse hook, <200ms, gitleaks secret scanning | single agent, no fleet/wave concept |
| [mcp-sentinel](https://github.com/jakeefr/mcp-sentinel) / mcp-scan (Snyk) | MCP tool poisoning and rug-pull detection | supply-chain plane only |
| [Bernstein](https://github.com/anxkhn/bernstein) | orchestrator with HMAC-chained audit log, lethal-trifecta capability gate | audit-trail integrity, not behavioral detection |
| Runner-native (Claude Code hooks/permissions, Cursor sandbox) | static deny rules, per-tool prompts | per-vendor, no cross-runner policy, no correlation |

Nobody correlates runtime behavior against a **declared work contract**
(goal, allowed files, expected checks) across a fleet of heterogeneous
runners. That correlation is the thing Warden uniquely already has.

## 4. The EDR analogy, mapped honestly onto Warden

| EDR concept | Warden today | Gap to close |
|---|---|---|
| Sensor / telemetry | OTel GenAI-shaped JSONL event stream: every tool call, per agent, per unit | events come from runner stream output; observational, not inline |
| Asset inventory | manifest: which agent, which scope, which model, which branch | none |
| Detections | post-hoc only (audit gate at the end of a unit) | live rules over the event stream |
| Containment | worktree isolation bounds the file blast radius; branches quarantine output | no kill switch mid-run; no network/credential confinement |
| Response console | dashboard (timeline, agent graph, live feeds) | no alert surface, no one-click kill |
| Forensics | replayable per-unit event trace + logs + commits | already strong |

Two honest architectural limits:

1. Warden watches runners' event streams; it does not sit between the agent
   and its tools. True pre-execution blocking requires each CLI's hook
   mechanism (Claude Code `PreToolUse`, Cursor hooks). The right design is a
   Warden policy daemon plus thin per-runner hook packs that consult it,
   which is exactly how Nixis integrates, but fleet-aware.
2. Detection rules on tool-call metadata cannot see everything (an agent
   writing exfiltration code that runs later is caught by the audit gate,
   not the runtime watch). The two layers cover different halves: runtime
   watch covers *behavior during execution*; the audit gate covers *what
   lands in the branch*.

## 5. Verdict: in scope as a bounded epic, not as a pivot

- **Out of scope**: general agentic-AI security (enterprise agent fleets,
  network plane, shadow AI discovery, agent identity). Crowded, capitalized,
  incumbent-owned.
- **In scope**: **detection and response for coding-agent waves**, because
  Warden already owns the sensor (event stream), the contract (manifest
  scope), the blast-radius primitive (worktrees), and the console
  (dashboard). The unique detection class nobody else can write: *contract-
  aware* rules, e.g. "write outside declared `touches`", "shell command
  reading credentials no unit's goal justifies", "push to a remote the wave
  never declared". Generic tools cannot know what an agent was supposed to
  do; Warden always knows.

Proposed shape (`warden watch`, working name Sentinel):

1. **Detection rules over the existing event stream** (no new plumbing):
   credential-path reads (`.env`, `~/.ssh`, wallets: the literal s1ngularity
   inventory list), pipe-to-shell, base64-encode-then-network, new git
   remotes, force pushes, `--dangerously-skip-permissions`-style flags in
   spawned commands, tool-call bursts, and scope violations detected live
   instead of at audit time.
2. **Response primitives**: kill the unit's agent process, HALT-file the wave
   (REA proved the pattern), quarantine the branch with a `do-not-merge`
   marker, and surface the alert on the dashboard.
3. **Hook packs per runner** for inline pre-execution blocking where the CLI
   supports it, all consulting one wave-level policy.
4. **Forensic report per alert**: the unit's event trace, the offending tool
   call, the diff at that moment: the incident write-up generates itself.

This slots into the existing positioning without stretching it: Warden's
claim is "trust the output of your agent swarm"; Sentinel extends it to
"and watch it while it runs". Pre-merge gate + runtime watch + provenance
trail is a coherent trust stack, and the runtime piece reuses the audit
gate's fail-closed doctrine.

## 6. Sequencing recommendation

Ship the GitHub Action for `warden verify` first (roadmap #1; it compounds
adoption). Sentinel is roadmap #2: detections + kill switch over the
existing stream is roughly the same size as the verify feature was, and the
s1ngularity indicator list is a ready-made first rule pack with a real
incident to cite.
