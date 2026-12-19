"""The server's reading of the controls and score rules (rescue/judge/controls.py) against the shared
fixture the browser's copy (static/js/judge: model.js, flow_eval.js) is held to in
tests/browser/test_judge_controls_parity.py."""

import json
from pathlib import Path

import pytest

from rescue.judge import controls
from rescue.judge.controls import FlowContext, Round

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "judge_controls.json").read_text())
CASES, FLOW_CASES = FIXTURE["cases"], FIXTURE["flow_cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_server_resolves_an_entry_as_the_fixture_says(case):
    effects = controls.derive({"controls": case["controls"]}, case["values"])
    key = ("in_stretches", case["row"], "lop")
    bounds = case["bounds"]
    assert (
        controls.resolve(effects, key, case["entered"], bounds["min"], bounds["max"])
        == case["expect"]
    )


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


@pytest.mark.parametrize("case", FLOW_CASES, ids=[c["name"] for c in FLOW_CASES])
def test_the_server_applies_score_rules_as_the_fixture_says(case):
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
    assert got == case["expect"]
