"""The No show run status: the judge's button, the ranking, staff's undo and bulk action, the
Runs list filter."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages

from core.models import TournamentMembership
from core.roles import ROLES, Cap
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from inspection.tests.factories import LeagueInspectionFactory
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.models import RescueRankingConfig, RescueRun, RunPerson
from rescue.ranking import compute_ranking
from rescue.rules.service import time_limit
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    JUDGE_URLS,
    _edit_version,
    _judge_url,
    _member,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _runs_url,
    _staff,
)
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

NO_SHOW = RescueRun.Status.NO_SHOW


def _judge_world(**run):
    """A world whose run is judged on the typed Simulation page, the one that still takes the judge's
    no show as a form post (Line and Maze runs use ``rescue.judge``'s no-show endpoint)."""
    return _world(RESCUE_STAGE_TYPE_SIMULATION, **run)


def _world(stage_type=RESCUE_STAGE_TYPE_LINE, **run):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament, stage_type=stage_type)
    if stage_type == RESCUE_STAGE_TYPE_SIMULATION:
        run.setdefault("map", None)
    return tournament, stage, RescueRunFactory(stage=stage, **run)


@pytest.mark.parametrize("stage_type", list(JUDGE_URLS))
def test_the_judges_no_show_scores_zero_and_locks_the_run(client, stage_type):
    tournament, stage, run = _world(stage_type, status=RescueRun.Status.PENDING, score=0)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _judge_url(stage, run)

    page = client.get(url).content.decode()
    assert 'name="no_show"' in page and "No show" in page

    assert client.post(url, {"no_show": "1"}).status_code in (302, 303)
    run.refresh_from_db()
    limit = time_limit(stage.pk)
    assert limit and (run.status, run.score, run.raw_score, run.time_seconds) == (
        NO_SHOW,
        0,
        0,
        limit,
    )
    assert run.judge_log == {"no_show": True}

    # Locked like a signed run: a score is refused, the screen offers no button.
    client.post(url, {"judge_log_json": json.dumps({"tiles": {}, "LoPs": 0}), "score": "9"})
    run.refresh_from_db()
    assert (run.status, run.score) == (NO_SHOW, 0)
    assert 'name="no_show"' not in client.get(url).content.decode()


@pytest.mark.parametrize("stage_type", list(JUDGE_URLS))
@pytest.mark.parametrize("status", [RescueRun.Status.RUNNING, RescueRun.Status.SCORED])
def test_the_judges_no_show_never_wipes_a_run_with_a_result(client, stage_type, status):
    """The staff paths refuse it; so does the judge's button (a stale screen, a re-opened run)."""
    tournament, stage, run = _world(
        stage_type, status=status, score=40, raw_score=40, time_seconds=90
    )
    run.judge_log = {"tiles": {"1": ["checkpoint"]}}
    run.save()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _judge_url(stage, run)

    assert 'name="no_show"' not in client.get(url).content.decode()
    resp = client.post(url, {"no_show": "1"})

    run.refresh_from_db()
    assert (run.status, run.score, run.raw_score, run.time_seconds) == (status, 40, 40, 90)
    assert run.judge_log == {"tiles": {"1": ["checkpoint"]}}
    assert "only runs not yet started" in " ".join(str(m) for m in get_messages(resp.wsgi_request))


@pytest.mark.parametrize("locked", [RescueRun.Status.SIGNED, RescueRun.Status.NO_SHOW])
def test_a_signed_or_no_show_run_cannot_be_marked_no_show(client, locked):
    tournament, stage, run = _judge_world(status=locked, score=42, raw_score=42)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    client.post(_judge_url(stage, run), {"no_show": "1"})
    run.refresh_from_db()
    assert (run.status, run.score) == (locked, 42)


@pytest.mark.parametrize("stage_type", list(JUDGE_URLS))
def test_a_seated_judge_who_lost_the_judge_role_can_neither_score_nor_mark_no_show(
    client, stage_type
):
    tournament, stage, run = _world(stage_type, status=RescueRun.Status.PENDING, score=0)
    url = _judge_url(stage, run)
    judge = UserFactory()
    role = give_permission(judge, tournament, "rescue.judge")
    RunPerson.objects.create(run=run, user=judge, role="rescue.judge")
    client.force_login(judge)
    assert client.get(url).status_code == 200  # seated and holding the role

    role.delete()

    assert client.get(url).status_code == 403
    assert client.post(url, {"no_show": "1"}).status_code == 403
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING


def _games(rows, name):
    return next(r for r in rows if r.team.name == name)


def test_a_no_show_counts_as_a_played_run_scored_zero():
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    played = {"status": RescueRun.Status.SCORED, "normalization_group": "G"}
    RescueRunFactory(stage=stage, team=a, score=100, **played)
    RescueRunFactory(stage=stage, team=a, status=NO_SHOW, normalization_group="G", score=0)
    RescueRunFactory(stage=stage, team=b, score=60, **played)

    def ranked(mode, best_n):
        config = RescueRankingConfig(count_mode=mode, best_n=best_n)
        return compute_ranking(stage, config=config)[0]

    # Sum of the best two: the no-show is a second run worth 0 (A: 100 + 0, B: 60).
    rows = ranked(RescueRankingConfig.Counting.SUM, 2)
    assert len(_games(rows, "A").games) == 2
    assert [r.team.name for r in rows] == ["A", "B"]
    assert _games(rows, "A").final_score == Decimal(100)
    # Mean of normalized scores: A (1 + 0) / 2 = 0.5 falls behind B (60 / 100).
    rows = ranked(RescueRankingConfig.Counting.MEAN, 2)
    assert [r.team.name for r in rows] == ["B", "A"]
    assert _games(rows, "A").final_score < _games(rows, "B").final_score
    # Best one only: the no-show is not used, A keeps its 100.
    rows = ranked(RescueRankingConfig.Counting.SUM, 1)
    assert _games(rows, "A").final_score == Decimal(100)
    assert [g.used for g in _games(rows, "A").games] == [True, False]


def test_a_no_show_alone_ranks_the_team_with_zero():
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league)
    RescueRunFactory(stage=stage, team=team, status=NO_SHOW, score=0)

    rows = compute_ranking(stage)[0]
    assert [(r.team, r.final_score) for r in rows] == [(team, Decimal(0))]


def test_staff_set_and_undo_a_no_show_on_the_edit_form(client):
    tournament, stage, run = _world(status=RescueRun.Status.PENDING, score=0)
    client.force_login(_staff(tournament, "rescue.committee"))

    def edit(**changes):
        version = _edit_version(client, tournament, stage, run)
        url = _run_edit_url(tournament, stage.league, stage, run)
        resp = client.post(url, _run_edit_data(run, version, **changes))
        run.refresh_from_db()
        return resp

    # Whatever result the form carried, a no-show scores 0 and took the whole run time.
    assert edit(status="no_show", score=50, time_seconds=30).status_code == 302
    assert (run.status, run.score, run.raw_score, run.time_seconds) == (
        NO_SHOW,
        0,
        0,
        time_limit(stage.pk),
    )
    assert run.judge_log == {"no_show": True}

    assert edit(status="pending").status_code == 302
    assert (run.status, run.score, run.judge_log) == (RescueRun.Status.PENDING, 0, {})


def test_the_runs_list_filters_and_marks_no_shows_in_bulk(client):
    tournament, stage, shown = _world(status=RescueRun.Status.PENDING, score=0)
    round_ = RescueRoundFactory(stage=stage)
    signed = RescueRunFactory(stage=stage, round=round_, status=RescueRun.Status.SIGNED, score=70)
    gone = RescueRunFactory(stage=stage, status=NO_SHOW)
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _runs_url(tournament, stage.league, stage)

    assert [r.pk for r in client.get(url, {"status": "no_show"}).context["runs"]] == [gone.pk]
    assert "no_show" in [v for v, _ in client.get(url).context["status_choices"]]

    scored = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=55, raw_score=55)
    scored.judge_log = {"tiles": {"1": ["checkpoint"]}}
    scored.save()
    ticked = [shown.pk, signed.pk, scored.pk]
    resp = client.post(url, {"action": "set_status", "status": "no_show", "run_id": ticked})
    shown.refresh_from_db()
    signed.refresh_from_db()
    scored.refresh_from_db()
    assert (shown.status, shown.score, shown.judge_log) == (NO_SHOW, 0, {"no_show": True})
    # A run with a result is never wiped, however it was ticked.
    assert (signed.status, signed.score) == (RescueRun.Status.SIGNED, 70)
    assert (scored.status, scored.score, scored.raw_score) == (RescueRun.Status.SCORED, 55, 55)
    assert scored.judge_log == {"tiles": {"1": ["checkpoint"]}}
    assert "Left 2 run(s) as they are" in " ".join(str(m) for m in get_messages(resp.wsgi_request))


def test_the_bulk_no_show_needs_the_right_to_enter_results(client, monkeypatch):
    tournament, stage, run = _world(status=RescueRun.Status.PENDING, score=0)
    committee = ROLES["rescue.committee"]
    monkeypatch.setitem(
        ROLES, "rescue.committee", replace(committee, caps=committee.caps - {Cap.RESULTS_ENTER})
    )
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _runs_url(tournament, stage.league, stage)

    assert (
        client.post(
            url, {"action": "set_status", "status": "no_show", "run_id": [run.pk]}
        ).status_code
        == 403
    )
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING


def test_the_judges_no_show_follows_the_inspection_gate(client):
    tournament, stage, run = _judge_world(status=RescueRun.Status.PENDING, score=0)
    LeagueInspectionFactory(
        league=stage.league, mode="every_game", robots_per_team=1, on_missing="block"
    )
    run.team = TeamFactory(league=stage.league)
    run.save()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _judge_url(stage, run)

    assert 'name="no_show"' not in client.get(url).content.decode()
    resp = client.post(url, {"no_show": "1"})
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert "cannot play" in " ".join(str(m) for m in get_messages(resp.wsgi_request))


def test_a_judge_without_the_right_to_enter_results_is_not_offered_the_manual_edit(client):
    tournament, stage, run = _judge_world(status=RescueRun.Status.PENDING, score=0)
    url = _judge_url(stage, run)
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    RunPerson.objects.create(run=run, user=judge, role="rescue.judge")
    client.force_login(judge)
    page = client.get(url)
    assert page.status_code == 200 and "Manual edit instead" not in page.content.decode()
    client.force_login(_staff(tournament, "rescue.committee"))
    assert "Manual edit instead" in client.get(url).content.decode()


def test_a_no_shows_run_time_is_not_a_result_so_it_can_be_moved_back_without_wiping():
    from rescue.run_writes import has_result, plan_status, set_no_show

    _tournament, stage, run = _world(status=RescueRun.Status.PENDING, score=0)
    set_no_show(run, save=False)
    assert run.time_seconds == time_limit(stage.pk) > 0
    assert not has_result(run)
    assert plan_status(run, RescueRun.Status.PENDING) == (None, False)
    assert plan_status(run, RescueRun.Status.SCORED)[0] == "no result to mark as scored"
