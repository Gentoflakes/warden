import json

from warden.manifest import Manifest, errors, lint


def make(units, **kw):
    raw = {"name": "t", "units": units, **kw}
    return Manifest.from_dict(raw)


GOOD_GOAL = ("Fix the null handling in src/app/service.py lines 40-80: the loader "
             "returns None on missing keys and callers crash. Make load() raise "
             "KeyError with the missing key name and update both call sites in "
             "src/app/handlers.py to catch it. End state: tests/test_service.py green.")


def test_clean_manifest_has_no_findings():
    m = make([{
        "id": "a",
        "goal": GOOD_GOAL,
        "touches": ["src/app/service.py", "src/app/handlers.py", "tests/test_service.py"],
        "verify": ["pytest tests/test_service.py -q"],
    }])
    assert lint(m) == []


def test_duplicate_ids_and_unknown_dep_are_errors():
    m = make([
        {"id": "a", "goal": GOOD_GOAL, "touches": ["x.py"], "verify": ["pytest x.py"],
         "depends_on": ["ghost"]},
        {"id": "a", "goal": GOOD_GOAL, "touches": ["x.py"], "verify": ["pytest x.py"]},
    ])
    rules = {f.rule for f in errors(lint(m))}
    assert "duplicate-id" in rules
    assert "unknown-dep" in rules


def test_dependency_cycle_is_error():
    m = make([
        {"id": "a", "goal": GOOD_GOAL, "touches": ["a.py"], "verify": ["pytest a.py"], "depends_on": ["b"]},
        {"id": "b", "goal": GOOD_GOAL, "touches": ["b.py"], "verify": ["pytest b.py"], "depends_on": ["a"]},
    ])
    assert any(f.rule == "dep-cycle" for f in errors(lint(m)))


def test_verify_path_outside_touches_is_flagged():
    m = make([{
        "id": "a", "goal": GOOD_GOAL,
        "touches": ["src/app/service.py"],
        "verify": ["pytest tests/test_other.py -q"],
    }])
    assert any(f.rule == "verify-path-not-in-touches" for f in lint(m))


def test_thin_goal_is_flagged():
    m = make([{"id": "a", "goal": "fix the bug", "touches": ["a.py"], "verify": ["pytest a.py"]}])
    assert any(f.rule == "thin-goal" for f in lint(m))


def test_shared_wide_gate_on_parallel_units_is_flagged():
    m = make([
        {"id": "a", "goal": GOOD_GOAL, "touches": ["a.py"], "verify": ["pytest tests -q"]},
        {"id": "b", "goal": GOOD_GOAL, "touches": ["b.py"], "verify": ["pytest tests -q"]},
    ])
    assert any(f.rule == "shared-wide-gate" for f in lint(m))


def test_shared_gate_on_chained_units_is_fine():
    m = make([
        {"id": "a", "goal": GOOD_GOAL, "touches": ["a.py"], "verify": ["pytest tests -q"]},
        {"id": "b", "goal": GOOD_GOAL, "touches": ["b.py"], "verify": ["pytest tests -q"],
         "depends_on": ["a"]},
    ])
    assert not any(f.rule == "shared-wide-gate" for f in lint(m))


def test_touches_overlap_between_parallel_units_is_flagged():
    m = make([
        {"id": "a", "goal": GOOD_GOAL, "touches": ["shared.py"], "verify": ["pytest shared.py"]},
        {"id": "b", "goal": GOOD_GOAL, "touches": ["shared.py"], "verify": ["pytest shared.py"]},
    ])
    assert any(f.rule in ("touches-overlap", "shared-wide-gate") for f in lint(m))
