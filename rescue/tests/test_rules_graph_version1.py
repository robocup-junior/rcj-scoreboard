"""Version 1 rule graphs (``tickMap``, ``mapItem``, a list's rows source, a field's ``by``) still
load and score like today's bundled ones."""

import copy
import json

import pytest

from rescue.models import RescueRun
from rescue.rules import library
from rescue.rules.graph import dryrun, model
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.models import content_hash
from rescue.rules.service import rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.test_rules_service import PAYLOAD, _map_with_two_checkpoints
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db


def _bundled(name):
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    return next(e["definition"] for e in entries if e["name"] == name)


def as_version_1(graph: dict) -> dict:
    """The version 1 form of a bundled graph: what rule sets stored before map items went away."""
    old = copy.deepcopy(graph)
    old["version"] = 1
    for n in old["nodes"]:
        if n["type"] == "ticks":
            n["type"] = "tickMap"
            n["settings"]["mapItem"] = n["binds"].rsplit(".", 1)[1]
        elif n["type"] == "list":
            n["settings"]["rows"] = {"from": "judge", "what": "rows"}
            for f in n["settings"]["fields"]:
                f["by"] = "judge"
    return old


@pytest.mark.parametrize(
    "name", ["Rescue Line 2026", "Rescue Line Entry 2026", "Rescue Maze 2026", "Rescue Maze 2024"]
)
def test_a_version_1_graph_reads_as_the_bundled_one_and_scores_the_same(name):
    new = _bundled(name)
    old = as_version_1(new)
    assert old["version"] == 1 and model.read(old) == new
    assert old["version"] == 1, "reading must not change the stored graph"
    assert content_hash(old) == content_hash(new)
    for run in dryrun.sample_runs(new):
        assert evaluate(old, run) == evaluate(new, run)


def test_the_upgrade_keeps_unknown_keys_and_a_newer_version_is_refused():
    old = as_version_1(_bundled("Rescue Line 2026"))
    old["future"] = 1
    old["nodes"][0]["settings"]["future"] = {"a": 1}
    old["nodes"][1]["settings"]["future"] = 2
    new = model.read(old)
    assert new["future"] == 1
    assert [n["settings"].get("future") for n in new["nodes"][:2]] == [{"a": 1}, 2]
    with pytest.raises(model.GraphFormatError, match="version 3"):
        model.read({**new, "version": 3})


def test_a_stage_with_version_1_rules_scores_like_one_with_the_converted_rules():
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    new = copy.deepcopy(rule_set.definition)
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    payload = {**PAYLOAD, "LoPs": [1, 0]}
    expected = score_run(run, payload)["score"]
    assert expected > 0
    rule_set.definition = as_version_1(new)
    rule_set.save()
    assert score_run(run, payload)["score"] == expected
    assert RescueRun.objects.filter(pk=run.pk).exists()
