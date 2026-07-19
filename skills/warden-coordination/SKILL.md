---
name: warden-coordination
description: Run a Warden wave as the coordinator agent or human. Use at the start of any multi-unit change; covers sizing (how many agents), the map-partition-launch-monitor-audit-integrate loop, and integration discipline.
---

# Wave coordination

## How many agents (decide from complexity, never enthusiasm)

| Task shape | Agents |
|---|---|
| Question / lookup / single-file trivial edit | 0. Do it directly. |
| One bounded change (1 concern, <= ~3 files) | 0-1. Use a unit only if it must run unattended or isolated. |
| One risky/large bounded change | 1 edit unit (its audit agent is automatic). |
| Multi-seam plan (several independent concerns) | 1 read-only explore unit per seam FIRST, then 1 edit unit per disjoint file-set; cap 3-4 concurrent. |
| Repo-wide mechanical sweep | Many small parallel units (audit per unit is cheap). |

Never spin up agents for work you can finish faster yourself.

## The loop (repeat per wave until the plan is done)

1. **MAP** (read-only): explore units produce file:line inventories of every
   seam the wave touches.
2. **PARTITION** into manifest units per the `warden-manifest-authoring`
   skill. Run `warden lint` until clean.
3. **LAUNCH**: `warden run --manifest <m>`. The dashboard opens itself; keep
   it visible. The manifest is loaded once per run; re-run to pick up units
   added later (state is resumable, green units are skipped).
4. **MONITOR and NUDGE.** On unit FAILURE read its log and worktree diff,
   then `warden reset --unit <id>` and relaunch with a sharper goal (bake the
   diagnosis and the rejected fix shape into it). Never drop a failed unit
   silently. State files never say a process died: liveness is the process
   existing AND logs growing.
5. **AUDIT verdicts gate integration.** The independent auditor judges
   `git diff <fork_point>..HEAD` only; mid-wave integration merges are normal
   and never require unit rebases. Spot-check verdicts on units touching
   safety seams.
6. **INTEGRATE** (coordinator-owned): merge audited branches in dependency
   order. Re-run the full suite on the MERGE RESULT after every merge before
   fanning out dependents: two branches that are each green can conflict
   semantically with zero git conflicts.
7. **VERIFY LIVE.** Offline gates only catch regressions; they never prove
   the fix. End every wave with targeted live end-to-end checks, reading real
   outputs and logs.
8. **SWEEP**: delete legacy made dead by the wave and any throwaway
   scaffolding. Record new failure modes in the lessons ledger.

## Integration discipline

- A green branch does not imply a green merge. Whoever merges runs the suite
  on the merge result before pushing.
- PRs that commit generated artifacts must state the regeneration command in
  the PR body so the merger can refresh them.
- Test harnesses must call the SAME code path as production via a shared
  helper, never a parallel reimplementation of a gate.
- After merging units that add module-level imports, verify the application
  actually boots; test runners mask import-order crashes.

## Non-negotiables

- No symptom patches, ever. Fixes live in declared contracts, capabilities,
  and registry data, not in case handling. The audit agent fails such diffs.
- Token efficiency never trades against accuracy: audits and live
  verification are not skippable.
- The coordinator never writes unit code itself while a wave runs.
