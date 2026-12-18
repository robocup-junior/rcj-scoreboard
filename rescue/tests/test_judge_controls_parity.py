"""The server's reading of the controls (rescue/judge/controls.py) against the shared fixture the
browser's copy (static/js/judge/model.js) is held to in tests/browser/test_judge_controls_parity.py."""

import json
from pathlib import Path

import pytest

from rescue.judge import controls

CASES = json.loads((Path(__file__).parent / "fixtures" / "judge_controls.json").read_text())[
    "cases"
]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_server_resolves_an_entry_as_the_fixture_says(case):
    effects = controls.derive({"controls": case["controls"]}, case["values"])
    key = ("in_stretches", case["row"], "lop")
    bounds = case["bounds"]
    assert (
        controls.resolve(effects, key, case["entered"], bounds["min"], bounds["max"])
        == case["expect"]
    )
