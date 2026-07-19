"""Fuzzy model resolution.

Users say "opus", "sonnet thinking", "grok high", "codex xhigh". Runners
expose exact slugs like `claude-opus-4-8-thinking-high`. This module lists
what the active runner actually offers and resolves imprecise names against
that list, fail-closed: an ambiguous name is an error with suggestions, never
a silent guess.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List

from . import WardenError


@dataclass
class Resolution:
    query: str
    match: str = ""
    confident: bool = False
    candidates: List[str] = field(default_factory=list)


_SPLIT = re.compile(r"[^a-z0-9.]+")

# Common shorthand people use that does not appear literally in slugs.
_SYNONYMS: Dict[str, List[str]] = {
    "xhigh": ["extra", "x-high", "extrahigh"],
    "opus": ["claude"],
    "sonnet": ["claude"],
    "haiku": ["claude"],
    "gpt": ["openai"],
}


def _tokens(s: str) -> List[str]:
    return [t for t in _SPLIT.split(s.lower()) if t]


def _token_score(query_tokens: List[str], slug: str) -> float:
    """Fraction of query tokens present in the slug (substring match per token)."""
    slug_l = slug.lower()
    hit = 0
    for t in query_tokens:
        if t in slug_l:
            hit += 1
            continue
        if any(syn in slug_l for syn in _SYNONYMS.get(t, [])):
            hit += 0.5
    return hit / max(len(query_tokens), 1)


def resolve(query: str, available: List[str], aliases: Dict[str, str] | None = None) -> Resolution:
    """Resolve an imprecise model name against the runner's model list.

    Order: alias table, exact match, unique prefix/substring, token scoring
    with a confidence gap, difflib as tie-breaker. Prefers shorter slugs among
    equal scores (base variant over -fast variant).
    """
    res = Resolution(query=query)
    if not query or not available:
        return res
    q = query.strip()
    if aliases and q in aliases:
        res.match, res.confident = aliases[q], True
        return res
    lower_map = {a.lower(): a for a in available}
    if q.lower() in lower_map:
        res.match, res.confident = lower_map[q.lower()], True
        return res

    qt = _tokens(q)
    scored = sorted(
        ((_token_score(qt, a), -len(a), a) for a in available),
        key=lambda x: (x[0], x[1]),
        reverse=True,
    )
    top = [a for s, _, a in scored if s == scored[0][0] and s > 0]
    if scored[0][0] >= 1.0:
        # Every query token matched. Unique winner, or shortest slug wins when
        # the extras are only variant suffixes (-fast) of the same base.
        shortest = min(top, key=len)
        if len(top) == 1 or all(t.startswith(shortest) for t in top):
            res.match, res.confident = shortest, True
            res.candidates = top[:8]
            return res
        res.candidates = top[:8]
        return res

    # Weak token evidence: fall back to fuzzy string similarity.
    close = difflib.get_close_matches(q.lower(), [a.lower() for a in available], n=6, cutoff=0.55)
    res.candidates = [lower_map[c] for c in close] or [a for _, _, a in scored[:6] if _]
    if len(close) == 1:
        res.match, res.confident = lower_map[close[0]], True
    return res


def resolve_or_fail(query: str, available: List[str], aliases: Dict[str, str] | None = None,
                    context: str = "model") -> str:
    r = resolve(query, available, aliases)
    if r.confident:
        return r.match
    if not available:
        # Runner cannot enumerate models (offline, no auth, or no list
        # command). Trust the user's literal string; the runner will reject
        # it with its own error if bad.
        return query.strip()
    hint = "\n  ".join(r.candidates or available[:8])
    raise WardenError(
        f"Cannot confidently resolve {context} '{query}'. Did you mean one of:\n  {hint}\n"
        f"Use the exact slug, or add an alias in .warden/config.json under model_aliases."
    )
