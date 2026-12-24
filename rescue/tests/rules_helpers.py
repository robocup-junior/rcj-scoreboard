"""Shared setup for the rule graph tests: a stage scoring with a small hand-built rule graph, the
editor's URL and POST, the judge screens. Nothing here depends on the bundled rule sets."""

import copy
import json

from django.urls import reverse

from core.models import TournamentMembership
from core.rule_graph.model import content_hash
from rescue.models import RescueRun
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.service import rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.views_helpers import (
    _map_with_two_checkpoints,
    _member,
    _run_stage,
)

PAYLOAD = {"v": 2, "inputs": {}, "clock": {"seconds": 60}}


def small_rules() -> dict:
    """Line rules that score 20 + the ``bonus`` node's value (25 as built), whatever the run did."""
    b = GraphBuilder("line", "Small")
    b.add("base", "number", "Base", value="20")
    b.add("bonus", "number", "Bonus", value="5")
    b.add("add", "add", "Total")
    b.add("whole", "round", "Whole")
    b.many(["base.value", "bonus.value"], "add.terms")
    b.link("add.out", "whole.in")
    b.link("whole.out", "final.score")
    return b.graph


def use_definition(stage, definition):
    rule_set = rule_set_for(stage)
    rule_set.definition = definition
    rule_set.save()
    return rule_set


def rules_stage(*args, **kwargs):
    """A Line stage whose own copy of the rules is ``small_rules()``."""
    stage = _run_stage(*args, **kwargs)
    use_definition(stage, small_rules())
    return stage


def host_client(client, tournament):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return client


def scored_run(stage, payload=PAYLOAD):
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    for name, value in score_run(run, payload).items():
        setattr(run, name, value)
    if run.judge_log.get("v") == 2:  # a judged run is a submitted one
        run.judge_log["submitted"] = {"by": {"id": 0}, "at": "2026-12-17T10:00:00+00:00"}
    run.status = RescueRun.Status.SCORED
    run.save()
    return run


def stage_url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(name, kwargs={**kwargs, **extra})


def templates_url(stage):
    return stage_url("rescue:stage_rules", stage)


def edit_url(stage, rule_set):
    return stage_url("rescue:rule_set_edit", stage, rule_set=rule_set.pk)


def post(client, url, graph, action, **extra):
    raw = graph if isinstance(graph, str) else json.dumps(graph)
    if action == "save" and "base_hash" not in extra:  # what the page's hidden field holds
        pk = int(url.rstrip("/").rsplit("/", 1)[1])
        extra["base_hash"] = content_hash(RescueRuleSet.objects.get(pk=pk).definition)
    return client.post(url, {"action": action, "graph": raw, **extra})


def build_editor():
    """A stage of small rules and a host on it, for ``module_world(build_editor)``."""
    stage = rules_stage()
    host = _member(stage.league.tournament, TournamentMembership.Role.HOST)
    return stage, rule_set_for(stage), host


def editor(client, world=None):
    """A host on a stage of small rules: (stage, rule set, its editor URL, a copy of its graph).
    ``world``: what ``build_editor`` made once for the module (built here when left out)."""
    stage, rule_set, host = world or build_editor()
    client.force_login(host)
    return stage, rule_set, edit_url(stage, rule_set), copy.deepcopy(rule_set.definition)


def messages(resp):
    return " ".join(str(m) for m in resp.context["messages"])


def linked_rule_set(stage):
    return RescueStageRules.objects.get(stage=stage).rule_set
