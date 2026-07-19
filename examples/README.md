# Example manifests

## auth-hardening.manifest.json

A realistic 4-unit wave showing every manifest feature in context:

- an `explore` unit that maps the territory read-only,
- two parallel `edit` units with disjoint `touches`, self-contained goals
  (defect evidence, exact file:line pointers, required end-state), unit-scoped
  verify gates, and explicit NO-TOUCH notes for each other's files,
- a terminal integration unit that depends on both, receives their branches
  merged into its worktree, and owns the wave-wide `pytest tests -q` gate
  (wave-wide gates on parallel units get flagged by `warden lint`),
- fuzzy model names (`opus thinking high`) resolved against the runner's
  live model list at launch,
- `publish: "pr"` so each unit opens its own PR.

Copy it into your repo's `.warden/` directory, adapt paths and goals, then:

```bash
warden lint --manifest auth-hardening
warden run  --manifest auth-hardening
```

For the authoring rules behind this shape, read
[`skills/warden-manifest-authoring/SKILL.md`](../skills/warden-manifest-authoring/SKILL.md).
