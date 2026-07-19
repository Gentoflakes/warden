#!/usr/bin/env python3
"""Claude Code PreToolUse hook: inject pending Warden steering mid-attempt.

The prompt contract and boundary injection already guarantee delivery at
safe points; this hook makes delivery IMMEDIATE for Claude Code workers by
surfacing new steering as `additionalContext` on the very next tool call.

Wiring (once, in the repo Claude Code runs in, or in user settings):

    // .claude/settings.json
    {
      "hooks": {
        "PreToolUse": [
          {"matcher": "*", "hooks": [
            {"type": "command",
             "command": "python /abs/path/to/warden_steering_hook.py"}
          ]}
        ]
      }
    }

The Warden engine exports WARDEN_STEERING_INBOX / WARDEN_STEERING_ACK into
every worker process, so this hook is inert (instant exit 0, no output)
anywhere outside a Warden wave. It never blocks a tool call and never exits
non-zero: steering must not be able to break a worker.
"""
import json
import os
import re
import sys


def main() -> int:
    try:
        sys.stdin.read()  # hook input JSON is not needed; drain the pipe
    except Exception:
        pass
    inbox = os.environ.get("WARDEN_STEERING_INBOX", "")
    ack = os.environ.get("WARDEN_STEERING_ACK", "")
    if not inbox or not os.path.exists(inbox):
        return 0
    try:
        with open(inbox, encoding="utf-8", errors="replace") as f:
            pending = re.findall(r"^\[(s\d+)\]\s*(.*)$", f.read(), re.MULTILINE)
    except OSError:
        return 0
    if not pending:
        return 0

    # Inject each message once per session, not on every tool call: repeated
    # system reminders bury the conversation.
    cursor_path = inbox + ".hookcursor"
    seen = set()
    try:
        with open(cursor_path, encoding="utf-8") as f:
            seen = set(f.read().split())
    except OSError:
        pass
    new = [(mid, msg) for mid, msg in pending if mid not in seen]
    if not new:
        return 0
    try:
        with open(cursor_path, "a", encoding="utf-8") as f:
            f.write("".join(f"{mid}\n" for mid, _ in new))
    except OSError:
        return 0

    lines = "\n".join(f"[{mid}] {msg}" for mid, msg in new)
    context = (
        "OPERATOR STEERING (mandatory; just arrived while you are working). "
        "These instructions override your original goal where they conflict:\n"
        f"{lines}\n"
        f"After applying each one, append '[<id>] applied: <summary>' to {ack}"
    )
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": context,
        }
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
