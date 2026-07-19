"""Prompt assembly: shared worker rules, mode suffixes, audit rules.

Deliberately generic. Project-specific practices are injected from the
config's `rules_files` list, never hardcoded here.
"""
from __future__ import annotations

from typing import List

SHARED_RULES = """\
You are one worker in an orchestrated multi-agent change. Follow the project
rules EXACTLY. Before writing any code, read and obey these project documents
(paths are relative to your working directory):
{rules_files}

Non-negotiables (these apply to you identically to every other worker):
  1. Root-cause fixes only. NO hardcoding, NO test-case-specific text, NO
     temporary scaffolding left behind, NO shadow/fallback paths. Forbidden fix
     shapes (these ALWAYS mean you are patching a symptom, not the cause):
     string/regex matching on user text or model output to steer a decision;
     special-case conditionals for one case inside generic code; alias tables
     or keyword lists bolted on to make one case route; wording tuned to make
     a specific test pass.
  2. Make the smallest correct change that covers the whole root-cause pattern.
     Reuse existing code; do not duplicate or over-engineer. No comments that
     just narrate code. No unrelated refactors or formatting churn.
  3. Delete legacy/unused code you replace. No dead fallbacks left behind.
  4. Fail closed: never weaken validation or downgrade correctness errors to
     warnings.
  5. Re-read every file you changed; run lints/syntax checks on touched files
     and fix what you introduced.
  6. Stay strictly within the files listed in YOUR unit's scope below. Do NOT
     edit any file outside that scope; another worker owns it.
  7. NEVER restart shared services, modify environment files, or touch
     infrastructure unless your goal explicitly says to.
  8. Commit incrementally, ONE concern per commit, with a clear message.
  9. If a genuine finding makes the requested change impossible, stop and
     report it clearly instead of forcing a wrong change.
"""

NO_RULES_FILES = "  (none configured; follow the non-negotiables below)"

EXPLORE_SUFFIX = """\

MODE: READ-ONLY EXPLORATION. Do NOT edit, create, or delete any file and do
NOT commit. Produce a precise file:line inventory / analysis as your final
message.
"""

EDIT_SUFFIX = """\

MODE: EDIT. You are on an isolated git branch/worktree dedicated to this unit.
When the change is complete and self-verified, commit it (one concern per
commit) with a descriptive message. Do NOT merge or rebase.
"""

PUBLISH_PUSH = """\
After your FINAL commit passes self-verification, publish your work:
`git push -u origin {branch}`. If push fails, report the error in your final
message instead of retrying endlessly.
"""

PUBLISH_PR = """\
After your FINAL commit passes self-verification, publish your work:
`git push -u origin {branch}` and open a PR with
`gh pr create --base {pr_base} --head {branch} --title "<concise imperative
title>" --body "<what changed and why, verification evidence>"`. If a PR for
this branch already exists, just push. If push or PR creation fails, report
the error in your final message instead of retrying endlessly.
"""

FIX_FEEDBACK = """\
Your change did not pass its verification/audit gate. Fix the root cause (no
scaffolding, follow the project rules):
{detail}
"""

STEERING_CONTRACT = """\

=== OPERATOR STEERING CHANNEL ===
The operator can leave you instructions at ANY time while you work, in:
  {inbox}
Check that file at every safe point: after finishing each major step, before
every commit, and before declaring your unit done. If it lists instructions
you have not applied yet, they are MANDATORY and override your original goal
wherever they conflict. After applying one, append a line to
  {ack}
in the form: [<id>] applied: <one-line summary>
Never edit or delete the inbox file itself.
"""

AUDIT_RULES = """\
You are an independent read-only AUDITOR for one unit of an orchestrated
multi-agent change. Another agent has finished its work on this git branch.
Your job is to verify the work against the assigned goal. You must NOT edit,
create, delete, or commit anything.

Audit procedure (do all of it):
 1. Diff audit: run `git diff {base}..HEAD` (and `git log --oneline
    {base}..HEAD`). `{base}` is this unit's recorded FORK-POINT commit; judge
    the unit ONLY against it. The living integration branch may have advanced
    with sibling merges since the fork; that divergence is expected
    coordinator activity, NOT a defect of this unit. Never diff against a
    branch name or demand a rebase. Confirm every required deletion/addition
    in the goal actually happened: grep the tree for symbols the goal says
    must be GONE and for the ones that must EXIST.
 2. Scope audit: every file changed in `git diff {base}..HEAD` must be inside
    the unit's declared file scope.
 3. No-touch audit: seams the goal marks as owned by sibling units must be
    untouched.
 4. Fail-closed audit: no validation weakened, no errors downgraded to
    warnings, no silent fallbacks introduced, no hardcoded test-specific
    values.
 4b. Symptom-patch audit (automatic FAIL if found in the diff): string/regex
    matching on user text or model output to steer decisions; case-specific
    conditionals inside generic code; bolted-on alias/keyword tables to route
    one case; prompt text tuned to a specific test.
 5. Interface audit: exported functions/classes edited by this unit that have
    callers OUTSIDE the unit's scope must keep backward-compatible
    signatures/behavior (grep for external call sites and check them against
    the new signatures).
 6. Quality audit: no duplicate logic, no narrating comments, no unrelated
    changes.

Your FINAL message MUST contain a line that is exactly `AUDIT: PASS` or
`AUDIT: FAIL`, followed by your findings. For FAIL, list each defect precisely
(file:line, what is wrong, what the goal required) so the worker can fix it
without re-discovery.
"""


def build_worker_prompt(goal: str, unit_id: str, touches: List[str], mode: str,
                        rules_files: List[str], branch: str = "",
                        publish: str = "none", pr_base: str = "",
                        steering_inbox: str = "", steering_ack: str = "") -> str:
    rf = "\n".join(f"  - {p}" for p in rules_files) or NO_RULES_FILES
    scope = "\n".join(f"    - {p}" for p in touches) or "    (none declared)"
    if mode == "explore":
        suffix = EXPLORE_SUFFIX
    else:
        suffix = EDIT_SUFFIX
        if publish == "push":
            suffix += PUBLISH_PUSH.format(branch=branch)
        elif publish == "pr":
            suffix += PUBLISH_PR.format(branch=branch, pr_base=pr_base)
    if steering_inbox:
        suffix += STEERING_CONTRACT.format(inbox=steering_inbox, ack=steering_ack)
    return (
        f"{SHARED_RULES.format(rules_files=rf)}\n"
        f"=== YOUR UNIT: {unit_id} ===\n"
        f"{goal}\n\n"
        f"Files in YOUR scope (do not touch anything outside this list):\n{scope}\n"
        f"{suffix}"
    )


def build_audit_prompt(goal: str, unit_id: str, touches: List[str], base_commit: str) -> str:
    scope = "\n".join(f"    - {p}" for p in touches) or "    (none declared)"
    return (
        AUDIT_RULES.replace("{base}", base_commit)
        + f"\n=== UNIT UNDER AUDIT: {unit_id} ===\nGoal:\n{goal}\n\n"
        f"Declared file scope:\n{scope}\n"
    )


def parse_audit_verdict(text: str) -> bool:
    """Extract the auditor's verdict, tolerating preamble lines before it.

    Scans for lines that ARE the verdict (line-anchored, so quoted mentions in
    findings do not count). Markdown emphasis around the verdict line
    (`**AUDIT: PASS**`, `# AUDIT: FAIL`) is stripped: models decorate verdicts
    no matter how the prompt begs. Fail-closed: any FAIL line, or no verdict
    line at all, means fail. This function exists because a positional
    startswith parser once recorded a passing audit as FAIL, and a bold
    verdict once did the same to a live wave.
    """
    verdicts = []
    for ln in text.splitlines():
        bare = ln.strip().strip("*_#`>").strip().upper()
        if bare in ("AUDIT: PASS", "AUDIT: FAIL"):
            verdicts.append(bare)
    return bool(verdicts) and "AUDIT: FAIL" not in verdicts
