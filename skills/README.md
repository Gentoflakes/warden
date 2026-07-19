# Warden skills pack

Portable agent skills for the full plan-to-wave workflow. Each folder is a
standard `SKILL.md` skill usable in Claude Code, Cursor, and any agent that
reads skill files.

## The pipeline

```
/grill-me ............ relentless interview until you and the model share a design
/to-spec ............. synthesize the conversation into a spec (PRD)
/to-tickets .......... break the spec into tracer-bullet tickets with blocking edges
warden plan .......... compile spec + tickets into a lintable wave manifest
warden run ........... execute the wave: isolated worktrees, verify gates, audits
```

## Vendored skills (planning front-end)

These six skills are vendored from
[mattpocock/skills](https://github.com/mattpocock/skills) (MIT, Copyright (c)
2026 Matt Pocock; see `LICENSE-mattpocock-skills`). Copies are lightly
normalized (punctuation only); treat upstream as canonical.

| Skill | Purpose |
|---|---|
| `grill-me` / `grilling` | A relentless interview to sharpen a plan or design |
| `grill-with-docs` | Grilling anchored in the project's domain docs and ADRs |
| `to-spec` | Turn the conversation into a spec (PRD) |
| `to-tickets` | Break a spec into tickets with blocking edges (a DAG) |
| `handoff` | Compact the session into a document another agent can continue from |

## Warden skills (execution back-end)

| Skill | Purpose |
|---|---|
| `warden-manifest-authoring` | Write manifests that survive contact with reality; every rule maps to a real production failure |
| `warden-coordination` | Run a wave as a coordinator: map, partition, launch, monitor, audit, integrate |
| `warden-lessons-ledger` | Keep a SYMPTOM -> CAUSE -> RULE ledger so your agents stop repeating mistakes |
