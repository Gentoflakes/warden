# Research: the wedge. Why "we gate merges" is not enough, and what is

Date: 2026-07-20. Question under study: "helping you merge" is a feature,
not a wedge. What is the painful, budgeted, daily problem Warden should own
end to end?

## 1. The macro number: review is now the bottleneck of the industry

The 2025 DORA report (Google Cloud, with delivery telemetry from Faros AI
covering 22,000 developers across 4,000 teams; follow-up Faros data March
2026) is unambiguous about what AI did to delivery:

| Metric | Change with high AI adoption |
|---|---|
| PRs per developer | +98% |
| Median time-in-review | **+441.5%** |
| PRs merged with ZERO human review | +31.3% |
| Bugs per developer | 9% -> 54% |
| Incidents per PR | +242.7% |
| Code churn | +861% |

Review now consumes over 50% of total lead time in high-AI-adoption teams
(roughly 20% before). The throughput metrics look great while the stability
metrics collapse, which is exactly what you would expect when a doubled,
machine-generated PR stream hits an unchanged human review process.

DORA's own prescription: stop reviewing everything the same way; route
low-risk changes to automated gates; reserve scarce human attention for
high-risk changes. That prescription is a product description, and the
product does not fully exist.

## 2. The workflow that makes it urgent: overnight fleets are mainstream

Codex cloud, Cursor cloud agents, Devin, Copilot coding agent, Claude Code
async, plus a wave of home-built systems: the 2026 pattern is "queue 5-20
tickets, walk away, come back to PRs". Teams running six-agent upkeep
fleets around the clock describe mornings as: PRs waiting, reviews waiting
on the PRs, a standup email. Every vendor is optimizing the night. Nobody
owns the morning after: N branches of unknown trustworthiness, in unknown
merge order, with unknown interactions.

## 3. The research that says triage-by-evidence works

"Early-Stage Prediction of Review Effort in AI-Generated Pull Requests"
(Jan 2026, 33,707 agent PRs across 2,807 repos):

- Review effort is predictable at creation time from STRUCTURAL signals
  (files touched, patch size, file types): AUC 0.957. Text/semantics of the
  PR description predict nothing (CodeBERT AUC 0.52). "Review burden is
  dictated by what agents touch, not what they say."
- At a 20% review budget, structural triage intercepts 69% of total review
  effort.
- Agents are bimodal: 28% of PRs merge almost instantly; the rest enter
  iterative review loops where agents "ghost" (abandon) when pushed back,
  and plan-less multi-file sprawl is the strongest predictor of abandonment.

Implication: an evidence-ranked review queue is not speculative; it is the
single highest-leverage intervention the data supports. And Warden has
strictly better signals than any generic scorer, because it holds ground
truth no one else has: the declared contract (goal + scope), deterministic
gate history, independent audit verdicts and findings, attempt counts, and
the operator steering ledger.

## 4. The second half nobody owns: integration of parallel agent work

AgenticFlict (142k+ agent PRs across 59k+ repos): **27.67% of agent PRs hit
merge conflicts**, and textual conflicts are the visible slice; the quieter
failure is semantic (two branches that each compile, test green, and review
clean, but break main when combined). Practitioner writeups converge on the
same hand-rolled fixes: single-writer rules for hotspot files, dependency-
aware (topological) merge order, re-verification after every merge step, a
dedicated "integrator" role. All of that is manual choreography today.

Warden already holds every input that choreography needs: the dependency
DAG, declared file scopes, per-unit verify commands, and the branches
themselves.

## 5. Competitive map for the morning-after problem

| Lane | Players | What they solve | What they miss |
|---|---|---|---|
| Merge queues | Graphite, Aviator, Mergify, GitHub native | CI serialization into main | trust; they assume the PR is already worth merging |
| AI reviewers | CodeRabbit, Greptile, Copilot CR, Diamond | advisory comments on diffs | no contract, no re-execution, nothing gated |
| Risk scorers | Critique, MicroReview, Pullmint | 0-100 score from paths/diff stats | no ground truth: they guess risk; they never ran the gates |
| Deterministic transformation | Moderne/OpenRewrite | recipe-based mass migrations | complementary, not agentic; single-purpose |
| Session managers | Conductor, Claude Squad, vibe-kanban | running N agents | end at "here are your branches" |

Whitespace: nobody combines contract + execution history + independent
audit + conflict prediction + ordered, re-verified integration. Everyone
scores or serializes; nobody compresses review with evidence.

## 6. The wedge, restated

Old framing (weak): "Warden tells you which branches you can merge."
A gate is a feature. Features get absorbed.

New framing: **the human review budget is the scarcest resource in
software engineering now (+441% and climbing), and Warden is the system
that spends it optimally.** Concretely, Warden turns "N agent branches to
read" into:

1. a risk-ranked morning queue where every score line cites its evidence
   (audit verdicts, gate history, attempts, steering, scope drift), not a
   black-box number,
2. a conflict matrix and dependency-aware merge order computed before any
   human looks, and
3. an integration branch built stepwise with every unit's gates re-run
   after every merge, so semantic conflicts are caught at build time, not
   on main.

The reviewer's job collapses from "read ten diffs" to "spend a 20% review
budget where the evidence says it matters, then merge one verified
integration branch". That is a wedge: it attacks the industry's loudest
current number, it is measurable (review minutes per merged change), it
works with branches from ANY agent tool via `warden verify` + `warden
digest`, and the moat compounds, because every wave adds outcome data
(which model, which scope size, which goal shape survives audit) that
generic scorers can never see.

## 7. What this implies for the product (shipped in v0.3.0)

- `warden digest`: the morning queue. Per branch: evidence-cited risk
  score, band (merge-ready / focused review / deep review), the exact
  things a reviewer should look at, pairwise conflict matrix
  (`git merge-tree`, no checkout needed), and a recommended merge order
  (dependency DAG first, then ascending risk).
- `warden integrate`: the merge train. Builds `warden/<wave>/integration`
  from base, merges branches in digest order, re-runs each unit's verify
  commands after each merge step, stops on the first textual conflict or
  semantic break with a precise report. Never touches the base branch:
  the human merges ONE audited integration branch.
- Positioning: gate (run/verify) + control (steer) + morning queue
  (digest/integrate). Autonomy in, one reviewable decision out.

## 8. What was considered and NOT chosen as the wedge

- **Mass migrations / campaigns**: real budgets (Moderne's lane), but
  episodic pain, long enterprise sales, and a deterministic incumbent.
  Warden waves are already usable for campaigns; revisit as an expansion
  motion, not the wedge.
- **Compliance/provenance (EU AI Act, SOC2)**: growing checkbox, weak
  daily pull; falls out of the event stream + audit trail for free and
  stays on the roadmap as trailers.
- **Cost/model routing flywheel**: a moat that emerges from digest data
  (per-model audit pass rates per task shape), not a wedge on day one.
- **Runtime security (Sentinel)**: stays roadmap #2; it protects the same
  trust story but does not compress review, which is where the budget is.
