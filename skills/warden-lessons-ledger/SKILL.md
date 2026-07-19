---
name: warden-lessons-ledger
description: Maintain a SYMPTOM -> CAUSE -> RULE ledger of orchestration and engineering failures so agents stop repeating mistakes. Use after any failure that cost more than 10 minutes, and read it before launching any wave.
---

# The lessons ledger

Agents repeat mistakes because nothing remembers them. The ledger is a single
`LESSONS.md` in your repo (or `.warden/LESSONS.md`) that turns every
expensive failure into a rule the next wave obeys.

## Format (strict, so it stays scannable)

```markdown
N. **SYMPTOM in bold: what you observed, verbatim enough to grep for.**
   -> CAUSE: the actual mechanism, one or two sentences.
   -> RULE: the behavior change, stated as an imperative. Name the exact
      command, file, or check when one exists.
```

## Rules of the ledger

1. **Append on every failure that cost more than 10 minutes.** If it burned
   you once and the cause was non-obvious, it will burn someone (or some
   agent) again.
2. **Read it before every wave.** Put it in `rules_files` in
   `.warden/config.json` so every worker gets it injected automatically.
3. **Rules must be checkable.** "Be careful with worktrees" is not a rule.
   "Compare collected-test counts against the main checkout before trusting
   a green worktree suite" is.
4. **Promote recurring rules into machinery.** A rule that fires three times
   should become a lint rule, a verify command, or an engine behavior. The
   ledger is a staging area for automation, not a wall of shame.
5. **Keep entries compact.** One failure, three lines. Link evidence instead
   of pasting it.

## Seed entries that transfer to almost every project

1. **A passing audit was recorded as FAIL because the verdict parser used
   startswith.** -> Verdict formats drift. -> Parse line-anchored structural
   verdicts and fail closed on missing or conflicting verdicts.
2. **A whole wave died minutes after workers started fine.** -> A shared
   local backend process died under memory pressure and took every session
   with it. -> Isolated worktrees keep committed work safe; reset and
   relaunch instead of debugging ghosts.
3. **The worktree suite passed but ran far fewer tests than the main
   checkout.** -> Untracked gitignored test files never transfer into a fresh
   worktree. -> Compare collected-test counts before trusting green.
4. **A unit failed its gate although its own work was perfect.** -> Its gate
   included a wave-wide test that can only pass after ALL siblings land. ->
   Unit gates assert only what the unit owns; wave gates go on the last unit.
5. **The integration branch went red although every merged PR was green.** ->
   Two branches conflicted semantically with zero git conflicts. -> Re-run
   the full suite on the merge result after EVERY merge.
