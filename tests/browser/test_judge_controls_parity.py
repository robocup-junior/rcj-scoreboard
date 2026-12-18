"""The browser's copy of the controls' arithmetic (static/js/judge/model.js: controlEffect +
resolveEntry; flow_eval.js: expr, ruleEffects for the score rules) held to the same fixture as the
server's (rescue/tests/test_judge_controls_parity.py)."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = json.loads((ROOT / "rescue/tests/fixtures/judge_controls.json").read_text())
CASES, FLOW_CASES = FIXTURE["cases"], FIXTURE["flow_cases"]
MODEL = (ROOT / "static/js/judge/model.js").read_text()
FLOW = (ROOT / "static/js/judge/flow_eval.js").read_text()

RUN = """([c]) => {
  const M = window.RCJJudge.Model;
  const rows = [{ id: "cp:1", input: "in_stretches" }, { id: "cp:2", input: "in_stretches" }];
  const b = {
    controls: c.controls,
    inputs: { in_stretches: { rows: "stretches", fields: { lop: { min: c.bounds.min, max: c.bounds.max } } } },
    map: { rounds: rows },
  };
  const el = { link: { input: "in_stretches", field: "lop" } };
  const r = rows.find((x) => x.id === c.row);
  const fx = M.controlEffect(b, { controls: c.values }, el, r);
  return M.resolveEntry(fx, c.entered, M.bounds(b, el, r));
}"""


@pytest.fixture
def model_page(page):
    page.set_content("<html><body></body></html>")
    page.add_script_tag(content=MODEL)
    page.add_script_tag(content=FLOW)
    return page


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_browser_resolves_an_entry_as_the_fixture_says(model_page, case):
    assert model_page.evaluate(RUN, [case]) == case["expect"]


RUN_FLOW = """([c]) => {
  const M = window.RCJJudge.Model, F = window.RCJJudge.Flow, x = c.context;
  const b = {
    controls: c.controls,
    score_rules: c.score_rules,
    limit: null,
    run: { round: `Round ${x.round}` },
    map: { rounds: x.rounds.map((r) => ({ ...r, input: "in_stretches" })), facts: { victims: x.victims }, tiles: x.tiles, chips: {} },
  };
  const s = { controls: c.values, clock: x.clock_running ? { started_ms: 1 } : {} };
  // A rule set that still has controls with `when` rules is read through the model (it joins both).
  const legacy = Object.values(c.controls).some((k) => (k.when || []).length);
  const row = b.map.rounds.find((r) => r.id === c.key[1]);
  b.inputs = { [c.key[0]]: { rows: "stretches", fields: c.key[2] ? { [c.key[2]]: {} } : {} } };
  const fx = legacy && row
    ? M.controlEffect(b, s, { link: { input: c.key[0], field: c.key[2] } }, row)
    : F.ruleEffects(b, s, c.key, c.tile, { timeLeft: x.time_left, entered: x.entered, roundNo: x.round });
  const effect = fx && { set: fx.set == null ? null : fx.set, atLeast: fx.atLeast == null ? null : fx.atLeast, add: fx.add };
  return M.resolveEntry(effect, c.entered, c.bounds);
}"""


@pytest.mark.parametrize("case", FLOW_CASES, ids=[c["name"] for c in FLOW_CASES])
def test_the_browser_applies_score_rules_as_the_fixture_says(model_page, case):
    assert model_page.evaluate(RUN_FLOW, [case]) == case["expect"]
