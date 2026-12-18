"""The browser's copy of the controls' arithmetic (static/js/judge/model.js: controlEffect +
resolveEntry) held to the same fixture as the server's (rescue/tests/test_judge_controls_parity.py)."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "rescue/tests/fixtures/judge_controls.json").read_text())["cases"]
MODEL = (ROOT / "static/js/judge/model.js").read_text()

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
    return page


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_browser_resolves_an_entry_as_the_fixture_says(model_page, case):
    assert model_page.evaluate(RUN, [case]) == case["expect"]
