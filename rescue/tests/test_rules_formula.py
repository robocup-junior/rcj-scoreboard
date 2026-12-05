"""The Final score part: how the score is calculated, in words, and what counts towards it."""

from __future__ import annotations

import copy
import json

import pytest

from rescue.rules import engine, formula, library, schema
from rescue.tests.test_rules_editor import _fields

pytestmark = pytest.mark.django_db


def _sets():
    return {
        e["name"]: e for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    }


def _bundled(league_type):
    return [e for e in _sets().values() if e["league_type"] == league_type]


@pytest.mark.parametrize("entry", list(_sets().values()), ids=lambda e: e["name"])
def test_every_bundled_rule_set_reads_as_a_sentence_listing_what_feeds_each_term(entry):
    d = entry["definition"]
    got = formula.describe(d)
    assert got["sentence"].startswith("Final score = ")
    listed = {(s["section"], i["key"]) for s in got["steps"] for i in s["items"]}
    for section in ("elements", "bonuses", "multipliers", "deductions"):
        assert {(section, i["key"]) for i in d[section]} <= listed
    assert all(i["counts"] for s in got["steps"] for i in s["items"])
    order = [s["section"] for s in got["steps"] if s["section"]]
    assert order == sorted(order, key=["elements", "bonuses", "multipliers", "deductions"].index)
    assert got["notes"][0].startswith("Ties are broken by time")


def _named(name):
    return formula.describe(_sets()[name]["definition"])["sentence"]


def test_the_formulas_of_line_maze_and_simulation_read_as_their_rules_work():
    assert _named("Rescue Line 2026") == (
        "Final score = (points from the scoring elements + bonuses) \u00d7 multipliers, "
        "rounded to whole points (halves go up)."
    )
    assert _named("Rescue Maze 2026") == (
        "Final score = points from the scoring elements + bonuses \u2212 deductions, never below 0."
    )
    assert _named("Rescue Simulation 2026") == "Final score = points from the scoring elements."


def test_a_formula_without_bonuses_or_multipliers_leaves_them_out_and_unticked_terms_drop_out():
    d = copy.deepcopy(next(e for e in _sets().values() if e["league_type"] == "line")["definition"])
    for b in d["bonuses"]:
        b["counts"] = False
    text = formula.describe(d)["sentence"]
    assert "bonuses" not in text.split(",")[0]
    for m in d["multipliers"]:
        m["counts"] = False
    assert "multipliers" not in formula.describe(d)["sentence"]


def test_unticking_a_bonus_changes_the_final_score_and_the_breakdown_still_shows_it():
    d = next(e for e in _sets().values() if e["league_type"] == "line")["definition"]
    obs = engine.Observations if hasattr(engine, "Observations") else None
    assert obs is not None
    from rescue.rules.dryrun import sample

    filled = sample(d, filled=True)
    full = engine.evaluate(d, filled)
    off = copy.deepcopy(d)
    for b in off["bonuses"]:
        b["counts"] = False
    less = engine.evaluate(off, filled)
    bonus_total = sum(
        line["points"]
        for line in full.breakdown
        if line["element"] in {b["key"] for b in d["bonuses"]}
    )
    assert bonus_total > 0
    assert less.score != full.score
    shown = [line for line in less.breakdown if line.get("counts") is False]
    assert {line["element"] for line in shown} >= {
        line["element"]
        for line in full.breakdown
        if line["element"] in {b["key"] for b in d["bonuses"]}
    }


def test_an_unticked_element_another_bonus_adds_up_is_refused_at_its_tick():
    d = copy.deepcopy(_sets()["Rescue Maze 2026"]["definition"])
    key = d["elements"][0]["key"]
    d["bonuses"][0]["terms"].append({"element_points": key})
    assert schema.validate(d) == []
    d["elements"][0]["counts"] = False
    found = [(f, m) for _, _, f, m in schema.validate_detailed(d)]
    assert found and found[0][0] == f"counts_elements_{key}"
    assert d["bonuses"][0]["label"] in found[0][1]
    d["bonuses"][0]["counts"] = False
    assert schema.validate(d) == []


def test_counts_must_be_a_yes_or_no():
    d = copy.deepcopy(next(e for e in _sets().values() if e["league_type"] == "line")["definition"])
    d["bonuses"][0]["counts"] = "no"
    assert any(f == "counts" for _, _, f, _ in schema.validate_detailed(d))


def test_the_ticks_post_back_and_a_bonus_left_unticked_is_stored_as_not_counting():
    entry = next(e for e in _sets().values() if e["league_type"] == "line")
    d, league = entry["definition"], entry["league_type"]
    post = _fields(d, league)
    del post[f"final-0-counts_bonuses_{d['bonuses'][0]['key']}"]
    from rescue.rules import editor

    draft, errors = editor.read_draft(d, post, league)
    assert errors == {}
    assert draft["bonuses"][0]["counts"] is False
    assert all("counts" not in x for x in draft["bonuses"][1:])
