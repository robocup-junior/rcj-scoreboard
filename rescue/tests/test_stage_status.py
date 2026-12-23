"""A Rescue stage's status (Draft, Open, Complete): shown on its stage page, set there by hosts."""

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import League, Stage, TournamentMembership
from core.teams.schedule import published_runs
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import (
    _error_messages,
    _member,
    _rescue_league,
    _run_stage,
    _staff,
    _stage_url,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with its Rescue league."""
    tournament = TournamentFactory()
    return tournament, _rescue_league(tournament)


world = module_world(build_world)


def _stage(world, **overrides):
    """A new Line stage in the world's league."""
    tournament, league = world
    return _run_stage(tournament, league=league, **overrides)


def _status_url(stage):
    return reverse(
        "rescue:stage_status",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _host_client(client, tournament):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return client


@pytest.mark.sweep
def test_stage_page_shows_the_status_and_its_control_to_a_host(client, world):
    stage = _stage(world, status=Stage.Status.OPEN)
    tournament = stage.league.tournament

    html = _host_client(client, tournament).get(_stage_url(tournament, stage.league, stage))

    content = html.content.decode()
    assert "status Open" in content
    assert _status_url(stage) in content


@pytest.mark.sweep
def test_a_judge_sees_the_status_but_no_control(client, world):
    stage = _stage(world)
    tournament = stage.league.tournament
    client.force_login(_staff(tournament, "rescue.judge"))

    content = client.get(_stage_url(tournament, stage.league, stage)).content.decode()

    assert "status Draft" in content
    assert _status_url(stage) not in content


@pytest.mark.sweep
@pytest.mark.parametrize("role", [None, "rescue.committee"], ids=["host", "committee"])
def test_host_and_committee_open_a_draft_stage(client, role, world):
    stage = _stage(world)
    tournament = stage.league.tournament
    if role is None:
        _host_client(client, tournament)
    else:
        client.force_login(_staff(tournament, role))
    assert stage.status == Stage.Status.DRAFT

    resp = client.post(_status_url(stage), {"status": "open"})

    assert resp.status_code == 302
    assert resp.url == _stage_url(tournament, stage.league, stage)
    stage.refresh_from_db()
    assert stage.status == Stage.Status.OPEN
    assert [str(m) for m in get_messages(resp.wsgi_request)] == ["Status: Open."]


@pytest.mark.sweep
def test_the_status_change_is_audited(client, world):
    stage = _stage(world)
    _host_client(client, stage.league.tournament).post(_status_url(stage), {"status": "complete"})

    entry = LogEntry.objects.get_for_object(stage).get(action=LogEntry.Action.UPDATE)
    assert entry.changes_dict["status"] == ["draft", "complete"]


@pytest.mark.sweep
def test_opening_a_stage_lets_teams_and_the_public_see_its_runs(client, world):
    stage = _stage(world)
    run = RescueRunFactory(stage=stage)
    assert run not in published_runs(RescueRun.objects.all())

    _host_client(client, stage.league.tournament).post(_status_url(stage), {"status": "open"})

    assert run in published_runs(RescueRun.objects.all())


def test_a_stage_can_go_back_to_draft(client, world):
    stage = _stage(world, status=Stage.Status.COMPLETE)
    _host_client(client, stage.league.tournament).post(_status_url(stage), {"status": "draft"})
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT


def test_an_unknown_status_is_refused(client, world):
    stage = _stage(world)
    resp = _host_client(client, stage.league.tournament).post(
        _status_url(stage), {"status": "live"}
    )

    assert resp.status_code == 302
    assert _error_messages(resp) == ["Pick Draft, Open or Complete."]
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT


@pytest.mark.sweep
def test_a_judge_cannot_change_the_status(client, world):
    stage = _stage(world)
    client.force_login(_staff(stage.league.tournament, "rescue.judge"))

    resp = client.post(_status_url(stage), {"status": "open"})

    assert resp.status_code == 403
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT


@pytest.mark.sweep
def test_an_archived_tournament_refuses_the_change(client, world):
    stage = _stage(world)
    tournament = stage.league.tournament
    _host_client(client, tournament)
    tournament.is_archived = True
    tournament.save()

    resp = client.post(_status_url(stage), {"status": "open"})

    assert resp.status_code == 423
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT


def test_a_soccer_stage_is_not_found(client, world):
    tournament = world[0]
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    stage = StageFactory(league=league)

    resp = _host_client(client, tournament).post(_status_url(stage), {"status": "open"})

    assert resp.status_code == 404
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT
