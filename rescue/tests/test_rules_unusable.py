"""A rule set whose graph fails the editor's check or dry run never scores a run and never
re-scores one: a New rule set (a Final score node and no links) would give every run 0."""

import pytest

from core.rule_graph import model
from rescue.models import RescueRun
from rescue.rules.models import RescueRuleSetVersion
from rescue.rules.service import RulesCannotScore, score_run
from rescue.tests.rules_helpers import host_client, use_definition
from rescue.tests.views_helpers import _judge_url, _simulation_run, _simulation_stage

pytestmark = pytest.mark.django_db


def test_judging_with_a_stored_graph_that_fails_the_check_scores_nothing(client):
    stage = _simulation_stage()
    tournament = stage.league.tournament
    host_client(client, tournament)
    use_definition(stage, model.empty_graph("simulation", "Fresh"))
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    versions = RescueRuleSetVersion.objects.count()
    resp = client.post(
        _judge_url(stage, run),
        {"score": 3, "minutes": 1, "seconds": 2},
        follow=True,
    )
    text = " ".join(str(m) for m in resp.context["messages"])
    assert "The rules cannot score this run: " in text and "Run scored" not in text
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert RescueRuleSetVersion.objects.count() == versions  # no version taken for it
    with pytest.raises(RulesCannotScore, match="needs a link into"):
        score_run(run, {"score": 3, "minutes": 1, "seconds": 2})
