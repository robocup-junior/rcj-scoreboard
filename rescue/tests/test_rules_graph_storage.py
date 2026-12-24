"""Rule graphs in storage: versions, the judge log, old-format rows, a stored graph that cannot score."""

import json

import pytest

from rescue.constants import RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRun
from rescue.rules import preview, rescore
from rescue.rules.models import RescueStageRules
from rescue.rules.service import NoRuleSet, rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.rules_helpers import (
    host_client,
    rules_stage,
    scored_run,
    small_rules,
    stage_url,
    use_definition,
)
from rescue.tests.views_helpers import (
    _judge_url,
    _run_stage,
    _simulation_run,
    _simulation_stage,
)

pytestmark = pytest.mark.django_db

OLD_FORMAT = {"schema": 1, "elements": [], "bonuses": [], "multipliers": [], "deductions": []}


@pytest.mark.sweep
def test_moving_a_node_makes_no_new_version():
    stage = rules_stage()
    run = scored_run(stage)
    rule_set = rule_set_for(stage)
    before = rule_set.current_version()
    rule_set.definition["nodes"][0]["pos"] = {"x": 5, "y": 7}
    rule_set.save()
    assert rule_set.current_version() == before
    assert rescore.stale_count(stage) == 0
    assert run.rule_version == before


@pytest.mark.sweep
def test_changing_a_setting_makes_a_new_version():
    stage = rules_stage()
    rule_set = rule_set_for(stage)
    before = rule_set.current_version()
    set_node(rule_set.definition, "bonus", value="6")
    rule_set.save()
    assert rule_set.current_version().number == before.number + 1


def test_a_rule_set_in_an_old_format_never_500s(client):
    # Each stage type's judge screen is one view, so the default run takes one of each type and
    # both old formats between them (about 3 s per stage): a stage cannot take a second format.
    cases = (
        (OLD_FORMAT, _run_stage()),
        ({**small_rules(), "version": 3}, _run_stage(stage_type="maze")),
        (OLD_FORMAT, _simulation_stage()),
    )
    for stored, stage in cases:
        tournament = stage.league.tournament
        host_client(client, tournament)
        use_definition(stage, stored)
        if stage.stage_type == RESCUE_STAGE_TYPE_SIMULATION:
            run = _simulation_run(stage, status=RescueRun.Status.PENDING)
            data = {"score": 3, "minutes": 1, "seconds": 2}
        else:
            run = RescueRunFactory(
                stage=stage, map=RescueMapFactory(stage=stage), status=RescueRun.Status.PENDING
            )
            data = {}
        url = _judge_url(stage, run)
        assert client.get(url).status_code == 200
        if stage.stage_type == RESCUE_STAGE_TYPE_SIMULATION:
            assert b"no scoring rules yet" in client.post(url, data, follow=True).content
        run.refresh_from_db()
        assert run.status == RescueRun.Status.PENDING

        rules = client.get(stage_url("rescue:stage_rules", stage), follow=True)
        assert rules.status_code == 200 and b"old format" in rules.content
        assert client.get(stage_url("rescue:stage", stage)).status_code == 200
        assert client.get(stage_url("rescue:stage_rescore", stage)).status_code == 200
        rule_set = RescueStageRules.objects.get(stage=stage).rule_set
        editor = client.get(stage_url("rescue:rule_set_edit", stage, rule_set=rule_set.pk))
        assert editor.status_code == 200 and b"old format" in editor.content


@pytest.mark.sweep
def test_scoring_stores_the_breakdown_by_node_json_safe_with_exact_fractions_as_n_and_d():
    stage = _run_stage()
    b = GraphBuilder("line", "Scaled")
    b.add("p", "number", "Fifty", value="50")
    b.add("f", "number", "Bonus factor", value="1.35")
    b.add("m", "multiply", "Scaled score")
    b.add("r", "round")
    b.many(["p.value", "f.value"], "m.factors")
    b.link("m.out", "r.in")
    b.link("r.out", "final.score")
    use_definition(stage, b.graph)
    run = scored_run(stage)
    breakdown = run.judge_log["breakdown"]
    assert all({"node", "kind", "value", "label"} <= set(entry) for entry in breakdown)
    assert json.loads(json.dumps(breakdown)) == breakdown
    assert next(e for e in breakdown if e["node"] == "m")["value"] == {"n": 135, "d": 2}
    assert run.score == 68  # 67.5 rounds half up
    assert run.judge_log["earned"] == {"score": 68, "time_seconds": None}


@pytest.mark.sweep
def test_a_rule_set_row_inserted_without_a_layout_gets_an_empty_one():
    """The release before this one creates rule sets with no ``layout`` column: the database fills it."""
    from django.db import connection

    from rescue.rules.models import RescueRuleSet, RescueRuleSetVersion

    table = RescueRuleSet._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} (kind, year, name, variant, notes, definition, archived, "
            "created_at, updated_at, league_type) "
            "VALUES ('standard', 2026, 'Old release', '', '', '{}', false, now(), now(), 'line')"
        )
    assert RescueRuleSet.objects.get(name="Old release").layout == {}
    assert RescueRuleSetVersion._meta.get_field("layout").db_default == {}


@pytest.mark.sweep
def test_a_map_row_inserted_without_a_course_check_gets_an_empty_one():
    """Likewise the release before this one: it knows no ``course_check`` on a map."""
    from django.db import connection

    from rescue.models import RescueMap

    stage = _run_stage()
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {RescueMap._meta.db_table} (stage_id, name, width, length, height, "
            "is_finished, live_victims, dead_victims, definition, created_at, updated_at) "
            "VALUES (%s, 'Old release', 4, 4, 1, false, 2, 1, '{}', now(), now())",
            [stage.pk],
        )
    assert RescueMap.objects.get(name="Old release").course_check == {}


@pytest.mark.sweep
def test_try_it_scores_a_draft_and_stores_nothing():
    stage = rules_stage()
    run = scored_run(stage)
    rule_set = rule_set_for(stage)
    draft = json.loads(json.dumps(rule_set.definition))
    set_node(draft, "bonus", value="9")
    tried = preview.try_it(rule_set, draft, str(run.pk))
    assert tried["score"] == run.score + 4 and tried["stored"] == run.score
    assert any(r["changed"] for r in tried["rows"])
    run.refresh_from_db()
    assert run.score == 25 and run.rule_version.number == 1
    assert preview.try_it(rule_set, draft, "")["score"] >= 0


@pytest.mark.sweep
def test_a_garbled_stored_graph_is_no_rule_set_not_a_crash():
    stage = _run_stage()
    use_definition(stage, {"format": "rcj-rule-graph", "version": 9, "nodes": [], "links": []})
    with pytest.raises(NoRuleSet, match="version 9"):
        rule_set_for(stage)
    with pytest.raises(NoRuleSet, match="version 9"):
        score_run(RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage)), {"v": 2})


@pytest.mark.sweep
def test_a_node_that_fails_on_a_run_is_no_rule_set_not_a_crash():
    stage = _run_stage()
    b = GraphBuilder("line", "Broken")
    b.add("p", "number", "Ten", value="10")
    b.add("s", "sum", "Total")  # a Sum of one number, not of a column of rows
    b.link("p.value", "s.in")
    b.link("s.out", "final.score")
    use_definition(stage, b.graph)
    run = RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage))
    with pytest.raises(NoRuleSet, match="cannot score"):
        score_run(run, {"v": 2})
