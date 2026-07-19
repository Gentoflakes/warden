from warden.models import resolve, resolve_or_fail
from warden.prompts import parse_audit_verdict


# ---- audit verdict parsing (fail-closed) ---------------------------------- #

def test_verdict_pass_with_preamble():
    assert parse_audit_verdict("I reviewed everything.\nAUDIT: PASS\nAll good.") is True


def test_verdict_fail_wins_over_pass():
    assert parse_audit_verdict("AUDIT: PASS\n...wait\nAUDIT: FAIL") is False


def test_no_verdict_means_fail():
    assert parse_audit_verdict("looks fine to me!") is False


def test_quoted_mention_does_not_count():
    text = 'The rules say I must print "AUDIT: PASS or AUDIT: FAIL" at the end.'
    assert parse_audit_verdict(text) is False


def test_bold_markdown_verdict_counts():
    # A live cursor-agent auditor wrote exactly this and a strict parser
    # recorded a passing audit as FAIL.
    assert parse_audit_verdict("findings...\n\n**AUDIT: PASS**\n\nAll good.") is True
    assert parse_audit_verdict("### AUDIT: FAIL\n- defect at x.py:3") is False


# ---- fuzzy model resolution ------------------------------------------------ #

CURSOR_MODELS = [
    "auto",
    "claude-opus-4-8-thinking-high",
    "claude-opus-4-8-thinking-high-fast",
    "claude-opus-4-8-high",
    "claude-sonnet-5-thinking-high",
    "cursor-grok-4.5-high",
    "cursor-grok-4.5-high-fast",
    "gpt-5.3-codex-xhigh",
    "gemini-3.1-pro",
    "composer-2.5",
]


def test_exact_match():
    r = resolve("cursor-grok-4.5-high", CURSOR_MODELS)
    assert r.confident and r.match == "cursor-grok-4.5-high"


def test_imprecise_opus_thinking_high():
    r = resolve("opus thinking high", CURSOR_MODELS)
    assert r.confident and r.match == "claude-opus-4-8-thinking-high"


def test_imprecise_grok_high():
    r = resolve("grok high", CURSOR_MODELS)
    assert r.confident and r.match == "cursor-grok-4.5-high"


def test_prefers_base_over_fast_variant():
    r = resolve("grok 4.5 high", CURSOR_MODELS)
    assert r.confident and not r.match.endswith("-fast")


def test_ambiguous_raises_with_suggestions():
    import pytest
    from warden import WardenError
    with pytest.raises(WardenError) as e:
        resolve_or_fail("claude", CURSOR_MODELS)
    assert "claude" in str(e.value)


def test_alias_wins():
    r = resolve("fast-audit", CURSOR_MODELS, aliases={"fast-audit": "composer-2.5"})
    assert r.confident and r.match == "composer-2.5"


def test_unknown_list_passes_through():
    assert resolve_or_fail("brand-new-model", []) == "brand-new-model"
