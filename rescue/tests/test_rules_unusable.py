"""A rule set whose graph fails the editor's check or dry run never scores a run and never
re-scores one: a New rule set (a Final score node and no links) would give every run 0."""

import logging

import pytest

from core.rule_graph import model
from core.rule_graph.evaluate import NodeError
from core.rule_graph.nodes import NODE_FUNCS, RuleError
from core.tests.factories import UserFactory
from rescue.models import RescueRun
from rescue.rules import rescore
from rescue.rules.models import RescueRuleSetVersion
from rescue.rules.service import RulesCannotScore, rule_set_for, score_run, unusable_reason
from rescue.tests.rules_helpers import PAYLOAD, host_client, rules_stage, scored_run, use_definition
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


@pytest.mark.sweep
def test_re_score_lists_every_run_with_the_reason_and_writes_nothing():
    stage = rules_stage()
    runs = [scored_run(stage), scored_run(stage)]
    scores = [run.score for run in runs]
    use_definition(stage, model.empty_graph("line", "Fresh"))
    rows = rescore.plan(stage)
    assert len(rows) == 2 and all(row.new is None for row in rows)
    assert all(row.why.startswith("The rules cannot score this run: ") for row in rows)
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 0
    assert rescore.stale_count(stage) == 0
    for run, score in zip(runs, scores, strict=True):
        run.refresh_from_db()
        assert run.score == score != 0


def _engine_fault(monkeypatch, error):
    stage = rules_stage()
    run = scored_run(stage)  # also remembers the verdict on the graph: it passes
    assert unusable_reason(rule_set_for(stage).definition) is None

    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setitem(NODE_FUNCS, "final", broken)
    return run


@pytest.mark.sweep
def test_an_engine_fault_is_logged_with_its_traceback_and_the_judge_sees_the_same_sentence(
    monkeypatch, caplog
):
    run = _engine_fault(monkeypatch, AttributeError("oops"))
    with (
        caplog.at_level(logging.ERROR, logger="rescue.rules.service"),
        pytest.raises(RulesCannotScore, match="AttributeError: oops"),
    ):
        score_run(run, PAYLOAD)
    (record,) = caplog.records
    assert record.exc_info and isinstance(record.exc_info[1], NodeError)
    assert isinstance(record.exc_info[1].__cause__, AttributeError)


@pytest.mark.sweep
def test_a_rule_error_is_not_logged_as_a_fault(monkeypatch, caplog):
    run = _engine_fault(monkeypatch, RuleError("gives nothing"))
    with (
        caplog.at_level(logging.ERROR, logger="rescue.rules.service"),
        pytest.raises(RulesCannotScore, match="gives nothing"),
    ):
        score_run(run, PAYLOAD)
    assert caplog.records == []
