# Runner-native integrations

Warden's steering channel works on every runner through the prompt contract
and boundary injection (see the README section "Steer a running wave").
These integrations make delivery faster on runners that expose hook systems.

| Runner | Mechanism | Latency without it | Latency with it |
|---|---|---|---|
| Claude Code | `claude/warden_steering_hook.py` as a PreToolUse hook | next safe point or attempt boundary | next tool call |
| Cursor, Codex, OpenCode | prompt contract + boundary injection | next safe point or attempt boundary | (hook support tracked on the roadmap) |

## Claude Code

Copy or reference the hook in the settings of the repo your waves run in:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "*", "hooks": [
        {"type": "command",
         "command": "python /abs/path/to/integrations/claude/warden_steering_hook.py"}
      ]}
    ]
  }
}
```

The engine exports `WARDEN_STEERING_INBOX` and `WARDEN_STEERING_ACK` into
every worker process. Outside a Warden wave those variables are absent and
the hook exits instantly with no output, so it is safe to install globally.
