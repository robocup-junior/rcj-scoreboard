"""The server's reading of the controls and score rules (rescue/judge/controls.py) against the shared
fixture the browser's copy (static/js/judge: model.js, flow_eval.js) is held to in
tests/browser/test_judge_controls_parity.py."""

import json
from pathlib import Path

from rescue.judge import controls
from rescue.judge.controls import FlowContext, Round

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "judge_controls.json").read_text())
CASES, FLOW_CASES = FIXTURE["cases"], FIXTURE["flow_cases"]


def context_of(raw: dict) -> FlowContext:
    """The context a caller builds: the round number and the time left come from the raw facts of
    the run (the browser derives them from the same ones)."""
    facts = raw["raw"]
    return FlowContext(
        rounds=tuple(Round(**r) for r in raw["rounds"]),
        victims=raw["victims"],
        tiles=raw["tiles"],
        entered=tuple(raw["entered"]),
        clock_running=facts["clock_running"],
        time_left=controls.time_left(facts["limit"], facts["clock_seconds"]),
        round=controls.round_number(facts["round_name"]),
    )


def test_the_server_resolves_entries_and_applies_score_rules_as_the_fixture_says():
    wrong = []
    for case in CASES:
        effects = controls.derive({"controls": case["controls"]}, case["values"])
        key = ("in_stretches", case["row"], "lop")
        bounds = case["bounds"]
        got = controls.resolve(effects, key, case["entered"], bounds["min"], bounds["max"])
        if got != case["expect"]:
            wrong.append((case["name"], got, case["expect"]))
    for case in FLOW_CASES:
        layout = {"controls": case["controls"], "score_rules": case["score_rules"]}
        effects = controls.derive(layout, case["values"], context_of(case["context"]))
        bounds = case["bounds"]
        got = controls.resolve(
            effects,
            tuple(case["key"]),
            case["entered"],
            bounds["min"],
            bounds["max"],
            tile=case["tile"],
        )
        if got != case["expect"]:
            wrong.append((case["name"], got, case["expect"]))
    assert CASES and FLOW_CASES and not wrong
