"""A Rescue stage's status (Draft, Open, Complete): set by hosts on its stage page."""

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages

from core.models import Stage
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.publishing import published_runs
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import (
    _error_messages,
    _rescue_league,
    _run_stage,
)
from tests.helpers import change, make_caller, url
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


def _host_client(client, tournament):
    client.force_login(make_caller("host", tournament))
    return client


@pytest.mark.sweep
def test_the_status_change_is_audited(client, world):
    stage = _stage(world)
    _host_client(client, stage.league.tournament).post(
        url("rescue:stage_status", stage),
        {"status": "complete"},
    )

    entry = LogEntry.objects.get_for_object(stage).get(action=LogEntry.Action.UPDATE)
    assert entry.changes_dict["status"] == ["draft", "complete"]


@pytest.mark.sweep
def test_opening_a_stage_lets_teams_and_the_public_see_its_runs(client, world):
    stage = _stage(world)
    run = RescueRunFactory(stage=stage)
    assert run not in published_runs(RescueRun.objects.all())

    _host_client(client, stage.league.tournament).post(
        url("rescue:stage_status", stage),
        {"status": "open"},
    )

    assert run in published_runs(RescueRun.objects.all())


def test_a_stage_can_go_back_to_draft(client, world):
    stage = _stage(world, status=Stage.Status.COMPLETE)
    tournament = stage.league.tournament
    resp = _host_client(client, tournament).post(
        url("rescue:stage_status", stage),
        {"status": "draft"},
    )
    assert resp.status_code == 302 and resp.url == url("rescue:stage", stage)
    assert [str(m) for m in get_messages(resp.wsgi_request)] == ["Status: Draft."]
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT


def test_an_unknown_status_is_refused(client, world):
    stage = _stage(world)
    resp = _host_client(client, stage.league.tournament).post(
        url("rescue:stage_status", stage),
        {"status": "live"},
    )

    assert resp.status_code == 302
    assert _error_messages(resp) == ["Pick Draft, Open or Complete."]
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT


@pytest.mark.sweep
def test_an_archived_tournament_refuses_the_change(client, world):
    stage = _stage(world)
    tournament = stage.league.tournament
    _host_client(client, tournament)
    change(tournament, is_archived=True)

    resp = client.post(url("rescue:stage_status", stage), {"status": "open"})

    assert resp.status_code == 423
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT
