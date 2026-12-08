"""Rule graphs in storage: versions, hashing, the judge log, old-format rows, the editor page."""

import json

import pytest
from django.urls import reverse

from rescue.models import RescueRun
from rescue.rules import library, preview, rescore
from rescue.rules.graph import model
from rescue.rules.service import NoRuleSet, rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder, bundled, set_node
from rescue.tests.test_judging_line import _judge_url as line_judge_url
from rescue.tests.test_judging_maze import _judge_url as maze_judge_url
from rescue.tests.test_judging_simulation import (
    _judge_url as sim_judge_url,
)
from rescue.tests.test_judging_simulation import _simulation_run, _simulation_stage
from rescue.tests.test_rules_service import _host_client, _scored_run
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db

OLD_FORMAT = {"schema": 1, "elements": [], "bonuses": [], "multipliers": [], "deductions": []}


def _use_definition(stage, definition):
    rule_set = rule_set_for(stage)
    rule_set.definition = definition
    rule_set.save()
    return rule_set


def _stage_url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(name, kwargs={**kwargs, **extra})


def test_moving_a_node_makes_no_new_version():
    stage = _run_stage()
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    before = rule_set.current_version()
    rule_set.definition["nodes"][0]["pos"] = {"x": 5, "y": 7}
    rule_set.save()
    assert rule_set.current_version() == before
    assert rescore.stale_counts(stage) == {}
    assert run.rule_version == before


def test_changing_a_setting_makes_a_new_version():
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    before = rule_set.current_version()
    set_node(rule_set.definition, "fx_5.out", value="6")
    rule_set.save()
    assert rule_set.current_version().number == before.number + 1


@pytest.mark.parametrize(
    "stored",
    [OLD_FORMAT, {**bundled("Rescue Line 2026"), "version": 3}],
    ids=["schema-1", "graph-version-3"],
)
def test_a_rule_set_in_an_old_format_never_500s(client, stored):
    line = _run_stage()
    maze = _run_stage(stage_type="maze")
    sim = _simulation_stage()
    cases = [
        (line, line_judge_url, RescueMapFactory(stage=line), {}),
        (maze, maze_judge_url, RescueMapFactory(stage=maze), {}),
        (sim, sim_judge_url, None, {"score": 3, "minutes": 1, "seconds": 2}),
    ]
    for stage, judge_url, run_map, post in cases:
        tournament = stage.league.tournament
        _host_client(client, tournament)
        _use_definition(stage, stored)
        run = (
            _simulation_run(stage, status=RescueRun.Status.PENDING)
            if run_map is None
            else RescueRunFactory(stage=stage, map=run_map, status=RescueRun.Status.PENDING)
        )
        url = judge_url(tournament, stage.league, stage, run)
        assert client.get(url).status_code == 200
        resp = client.post(url, post if run_map is None else {"judge_log_json": "{}"}, follow=True)
        assert b"no scoring rules yet" in resp.content
        run.refresh_from_db()
        assert run.status == RescueRun.Status.PENDING

        rules = client.get(_stage_url("rescue:stage_rules", stage))
        assert rules.status_code == 200 and b"old format" in rules.content
        assert client.get(_stage_url("rescue:stage", stage)).status_code == 200
        assert client.get(_stage_url("rescue:stage_rescore", stage)).status_code == 200
        editor = client.get(
            _stage_url("rescue:rule_set_edit", stage, rule_set=rule_set_for_row(stage).pk)
        )
        assert editor.status_code == 200 and b"old format" in editor.content


def rule_set_for_row(stage):
    from rescue.rules.models import RescueStageRules

    return RescueStageRules.objects.get(stage=stage).rule_set


def test_scoring_stores_the_breakdown_by_node_and_json_safe():
    stage = _run_stage()
    run = _scored_run(stage)
    breakdown = run.judge_log["breakdown"]
    assert breakdown and all({"node", "kind", "value", "label"} <= set(b) for b in breakdown)
    assert json.loads(json.dumps(breakdown)) == breakdown
    assert run.judge_log["earned"] == {"score": run.score, "time_seconds": None}


def test_the_judge_log_breakdown_holds_exact_fractions_as_n_and_d():
    stage = _run_stage()
    b = GraphBuilder("line", "Scaled")
    b.add("p", "number", "Fifty", value="50")
    b.add("f", "number", "Bonus factor", value="1.35")
    b.add("m", "multiply", "Scaled score")
    b.add("r", "round")
    b.many(["p.value", "f.value"], "m.factors")
    b.link("m.out", "r.in")
    b.link("r.out", "final.score")
    _use_definition(stage, b.graph)
    run = _scored_run(stage)
    scaled = next(e for e in run.judge_log["breakdown"] if e["node"] == "m")
    assert scaled["value"] == {"n": 135, "d": 2}
    assert run.score == 68  # 67.5 rounds half up


def test_try_it_scores_a_draft_and_stores_nothing():
    stage = _run_stage()
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    draft = json.loads(json.dumps(rule_set.definition))
    set_node(draft, "fx_5.out", value="9")
    tried = preview.try_it(rule_set, draft, str(run.pk))
    assert tried["score"] == run.score + 4 and tried["stored"] == run.score
    assert any(r["changed"] for r in tried["rows"])
    run.refresh_from_db()
    assert run.score == 25 and RescueRun.objects.get(pk=run.pk).rule_version.number == 1
    assert preview.try_it(rule_set, draft, "")["score"] >= 0


def test_a_garbled_stored_graph_is_no_rule_set_not_a_crash():
    stage = _run_stage()
    _use_definition(stage, {"format": "rcj-rule-graph", "version": 9, "nodes": [], "links": []})
    with pytest.raises(NoRuleSet, match="version 9"):
        rule_set_for(stage)
    with pytest.raises(NoRuleSet, match="version 9"):
        score_run(RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage)), {})


def test_a_node_that_fails_on_a_run_is_no_rule_set_not_a_crash():
    stage = _run_stage()
    b = GraphBuilder("line", "Broken")
    b.add("p", "number", "Ten", value="10")
    b.add("s", "sum", "Total")  # a Sum of one number, not of a column of rows
    b.link("p.value", "s.in")
    b.link("s.out", "final.score")
    _use_definition(stage, b.graph)
    run = RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage))
    with pytest.raises(NoRuleSet, match="cannot score"):
        score_run(run, {})


def test_loading_the_library_rebuilds_a_row_stored_in_another_version():
    library.load_bundled()
    row = library.library_rows().get(name="Rescue Line 2026")
    row.definition = {**row.definition, "version": 3}
    row.save()
    assert library.load_bundled() == 1
    row.refresh_from_db()
    assert row.definition["version"] == model.VERSION
