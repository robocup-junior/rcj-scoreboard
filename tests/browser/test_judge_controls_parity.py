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


RUN_FLOW = """([c, b]) => {
  const fx = window.RCJJudge.Flow.effectOn(b, c.values, c.context, c.key, c.tile);
  return window.RCJJudge.Model.resolveEntry(fx, c.entered, c.bounds);
}"""


@pytest.mark.parametrize("case", FLOW_CASES, ids=[c["name"] for c in FLOW_CASES])
def test_the_browser_applies_score_rules_as_the_fixture_says(model_page, case):
    assert (
        model_page.evaluate(
            RUN_FLOW, [case, {"controls": case["controls"], "score_rules": case["score_rules"]}]
        )
        == case["expect"]
    )


def node(node_id, kind, **fields):
    return {"id": node_id, "type": kind, "x": 0, "y": 0, **fields}


def doc_of(run_nodes, run_links, groups=("a",), flows=None, placed=("a",)):
    return {
        "groups": [{"id": g, "label": g, "members": []} for g in groups],
        "layouts": {"scoring": {"land": [{"ref": f"g:{g}"} for g in placed]}},
        "flows": {"run": {"nodes": run_nodes, "links": run_links}, **(flows or {})},
    }


LOOP = node("l", "loop", over="stretches", until="end")
FLOW_DOCS = {
    "a group shown under a stretches loop": doc_of(
        [LOOP, node("s", "act", do="show", tgt="g:a")], [{"from": "l", "to": "s"}]
    ),
    "a tiles loop": doc_of(
        [node("l", "loop", over="tiles", until="end"), node("s", "act", do="show", tgt="g:a")],
        [{"from": "l", "to": "s"}],
    ),
    "a show action with no input is not a show": doc_of(
        [node("s", "act", do="show", tgt="g:a")], []
    ),
    "a show with a condition and no loop is once": doc_of(
        [
            node("c", "src", key="m_zone"),
            node("k", "cond", val="yes"),
            node("s", "act", do="show", tgt="g:a"),
        ],
        [{"from": "c", "to": "k"}, {"from": "k", "to": "s"}],
    ),
    "the first show that hangs on a loop decides": doc_of(
        [
            node("c", "src", key="m_zone"),
            node("s1", "act", do="show", tgt="g:a"),
            LOOP,
            node("s2", "act", do="show", tgt="g:a"),
        ],
        [{"from": "c", "to": "s1"}, {"from": "l", "to": "s2"}],
    ),
    "a group only a switch reaches takes the place of the group that switches": doc_of(
        [LOOP, node("s", "act", do="show", tgt="g:a")],
        [{"from": "l", "to": "s"}],
        groups=("a", "b"),
        flows={
            "a": {"nodes": [node("w", "act", do="switch", tgt="g:b")], "links": []},
            "b": {"nodes": [], "links": []},
        },
    ),
    "a group that has its own tile does not follow a switch": doc_of(
        [LOOP, node("s", "act", do="show", tgt="g:a")],
        [{"from": "l", "to": "s"}],
        groups=("a", "b"),
        placed=("a", "b"),
        flows={
            "a": {"nodes": [node("w", "act", do="switch", tgt="g:b")], "links": []},
            "b": {"nodes": [], "links": []},
        },
    ),
    "a Run-flow switch on a map fact takes the shown group's place": doc_of(
        [
            LOOP,
            node("s", "act", do="show", tgt="g:a"),
            node("z", "src", key="m_zone"),
            node("w", "act", do="switch", tgt="g:b"),
        ],
        [{"from": "l", "to": "s"}, {"from": "z", "to": "w"}],
        groups=("a", "b"),
        flows={"a": {"nodes": [], "links": []}, "b": {"nodes": [], "links": []}},
    ),
}


@pytest.mark.parametrize("name", FLOW_DOCS)
def test_the_browser_gives_every_group_the_repeat_the_server_gives(model_page, name):
    from rescue.judge import flows

    doc = FLOW_DOCS[name]
    for group in doc["groups"]:
        ours = model_page.evaluate(
            "([doc, id]) => RCJJudge.Flow.repeatOf({ screen: doc }, doc.groups.find((g) => g.id === id))",
            [doc, group["id"]],
        )
        assert ours == (flows.repeat_of(doc, group["id"]) or "never"), group["id"]
        slot = model_page.evaluate(
            "([doc, id]) => RCJJudge.Flow.slotOf({ screen: doc }, id)", [doc, group["id"]]
        )
        assert slot == flows.root_slot(doc, group["id"]), group["id"]


def test_a_switch_that_reads_only_the_map_holds_while_its_condition_does(model_page):
    def flow(source, block=None):
        src = node("src", "src", key=source, **({"block": block} if block else {}))
        return {
            "nodes": [
                src,
                node("c", "cond", val="yes"),
                node("sw", "act", do="switch", tgt="g:zone", scope="tile"),
            ],
            "links": [{"from": "src", "to": "c"}, {"from": "c", "to": "sw"}],
        }

    groups = [{"id": g, "label": g, "members": []} for g in ("a", "zone", "asked")]
    bundle = {
        "screen": {
            "groups": groups,
            "blocks": [],
            "flows": {"a": flow("m_zone"), "asked": flow("answer", "q")},
        },
        "map": {"rounds": [{"id": "r1", "zone": False}, {"id": "r2", "zone": True}]},
    }
    drawn = model_page.evaluate(
        """(b) => {
          const F = window.RCJJudge.Flow;
          const on = (slot, i) => F.drawnGroup(b, { flow: {} }, slot, null, { round: b.map.rounds[i], tile: null });
          return [on("a", 0), on("a", 1), on("asked", 1)];
        }""",
        bundle,
    )
    assert drawn == ["a", "zone", "asked"]  # a switch that reads an answer waits for the tap

    bundle["screen"]["layouts"] = {"scoring": {"land": [{"ref": "g:a"}]}}
    loop = node("l", "loop", over="stretches", until="end")
    run = flow("m_zone")
    run["nodes"] += [loop, node("s", "act", do="show", tgt="g:a")]
    run["links"].append({"from": "l", "to": "s"})
    bundle["screen"]["flows"] = {"run": run}
    tapped = model_page.evaluate(
        """(b) => {
          const F = window.RCJJudge.Flow, s = { flow: { switched: { a: "asked" } } };
          return [0, 1].map((i) => F.drawnGroup(b, s, "a", null, { round: b.map.rounds[i], tile: null }));
        }""",
        bundle,
    )
    assert tapped == ["asked", "zone"]  # the map's switch takes the tile, whatever a tap put there
