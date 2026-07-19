---
name: warden-manifest-authoring
description: Write Warden wave manifests that survive contact with reality. Use when converting a spec, tickets, or a plan into a manifest of work units for autonomous coding agents, or when a wave failed and the manifest needs sharpening.
---

# Warden manifest authoring

A manifest describes a wave of work as a DAG of units. Workers cannot see
your conversation, the spec, or each other. Every rule below maps to a real
production failure; `warden lint` checks the mechanical ones, you own the
rest.

## Unit goals

1. **Self-contained or dead.** Each goal carries its own defect evidence,
   exact file:line pointers, and the required end-state. A worker starting
   from zero context must be able to execute it without guessing.
2. **Size the debt with a real inventory, not a truncated grep.** Before
   writing a "fix/drain all X" goal, enumerate X with the module's own
   inventory command and list the instances in the goal. A goal against a
   guessed inventory is impossible to satisfy and the audit will rightly fail
   the worker's correct partial work.
3. **Say what kind of fix is legal where.** If a diagnosis might cross the
   unit's scope, either pre-include the file with explicit constraints
   ("any guard relaxation is an automatic audit FAIL") or mandate
   STOP-and-report. Workers forced to choose between scope and goal will
   pick wrong.
4. **On relaunch after a failure, bake the failed attempt's diagnosis AND the
   rejected fix shape into the new goal** so the next worker starts ahead,
   not blind.

## Scope (`touches`)

5. **Complete and honest.** Every path the unit may create or edit, including
   test files its verify commands run. A verify command referencing a file
   outside `touches` makes the worker create it, then fail audit for scope
   violation. (`warden lint` flags this.)
6. **Explicit NO-TOUCH notes** in the goal for seams owned by sibling units.

## Dependencies (`depends_on`)

7. **Chain only real semantic dependencies** (one unit consumes another's
   output or API) and deletion sweeps that must follow their replacements.
8. **Distinguish logical conflicts from line-disjoint overlap.** Units that
   edit different rows of the same registry file do not need chaining: set
   `serialize_touches: false`, tell each unit to touch ONLY its own rows and
   never reformat shared regions, and resolve trivial adjacent-line conflicts
   at merge time. Chaining such units once serialized 2 hours of work that
   runs in 40 minutes.

## Verify gates

9. **Unit-scoped only.** A unit's verify may only assert what that unit owns
   or can affect. Wave-wide gates (full suite, catalog checks) belong solely
   on the LAST unit of the chain whose job is closing them. (`warden lint`
   flags shared wide gates on parallel units.)
10. **A gate over "the whole catalog" must load the catalog itself.** A gate
    that depends on import order or on whatever previous tests registered is
    meaningless when green.

## Models

11. Name models loosely if you like ("opus thinking high", "grok high");
    Warden resolves them against the runner's live model list and fails
    closed on ambiguity before any agent starts. Put a cheap fast model in
    `audit_model`: audits are read-only diff reviews and a fast model cuts
    unit wall time without touching code quality.

## Checklist before launching

- [ ] `warden lint --manifest <m>` is clean and warnings are consciously accepted
- [ ] Every goal readable by a stranger with zero context
- [ ] Verify commands run from the unit worktree root and exit non-zero on failure
- [ ] The last unit of each chain owns the wave-wide ratchet gates
- [ ] Sibling-owned seams have explicit NO-TOUCH notes
