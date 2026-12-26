"""A Rescue stage's status (Draft, Open, Complete): shown on its stage page, set there by hosts."""

import pytest
from django.urls import reverse

from core.models import League, Stage, TournamentMembership
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from rescue.tests.views_helpers import (
    _error_messages,
    _member,
    _rescue_league,
    _run_stage,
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


def test_a_soccer_stage_is_not_found(client, world):
    tournament = world[0]
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    stage = StageFactory(league=league)

    resp = _host_client(client, tournament).post(_status_url(stage), {"status": "open"})

    assert resp.status_code == 404
    stage.refresh_from_db()
    assert stage.status == Stage.Status.DRAFT
