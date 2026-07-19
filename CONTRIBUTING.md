# Contributing to Warden

Thanks for looking under the hood. Warden is small on purpose: a stdlib-only
engine, one adapter per agent CLI, and a set of rules earned in production.

## Ground rules

- **Zero runtime dependencies stays zero.** The engine and dashboard use the
  Python standard library only. Dev/test tooling can use packages.
- **Every lint rule and engine behavior needs a story.** If you add a rule to
  the manifest linter or a guard to the engine, the docstring or comment must
  say which failure mode it prevents. Rules without scars get rejected.
- **Fail closed.** No change may downgrade an error to a warning, default a
  missing verdict to pass, or silently guess an ambiguous model name.
- **No em dashes in any text.** Plain hyphens only.

## Setup

```bash
git clone https://github.com/Gentoflakes/warden && cd warden
python -m venv .venv && . .venv/bin/activate   # .venv\Scripts\activate on Windows
pip install -e . pytest
pytest tests -q          # 30 tests, no API key needed
warden demo --no-dash    # full lifecycle on the mock runner
```

## Adding a runner adapter

1. Create `warden/runners/<name>.py` subclassing `Runner`.
2. Implement `_command` (argv for one non-interactive run; the prompt arrives
   on stdin by default) and `_parse_line` (map your CLI's streaming output to
   `AgentEvent(kind="text")` and `AgentEvent(kind="tool", tool=..., arg=...)`,
   returning the final result text when your CLI emits it).
3. Implement `list_models()` if the CLI can enumerate models; return `[]` if
   it cannot (user input then passes through verbatim).
4. Register it in `warden/runners/__init__.py` and document quirks in the
   module docstring: that docstring is the adapter's contract.
5. Add a live smoke test note to your PR: one real single-unit wave with your
   runner, including the audit. CI cannot run vendor CLIs, so PRs must show
   the evidence.

## Tests

- Unit tests for pure logic (linter, resolver, verdict parsing).
- Engine behavior goes through the end-to-end mock harness in
  `tests/test_engine_e2e.py` (real git repos in tmp, deterministic mock
  agent). If your change affects scheduling, gating, or state, add a case
  there; directives like `MOCK:fail_verify_once` let you script failures.

## Commit style

Imperative subject, body explains the why and names the failure mode fixed
or prevented. One concern per commit.
