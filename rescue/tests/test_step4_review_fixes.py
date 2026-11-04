"""Regression tests for the step 4 (Materials) review findings, one section per finding."""

import json

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig
from rescue.materials import ensure_material, set_up_materials

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _review_url(league, page, kind, **extra):
    return reverse(
        f"materials:review_{page}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "kind": kind, **extra},
    )


# V4-4 ------------------------------------------------------------------------------------


def test_review_pages_of_a_material_that_is_not_set_up_create_no_config(
    client, host, tournament, league
):
    team = TeamFactory(league=league)
    form = _review_url(league, "team", "poster", team_pk=team.pk)
    assert client.get(form).status_code == 404
    config_url = _review_url(league, "config", "poster")
    assert client.post(config_url, {"blocks_json": "[]"}).status_code == 404
    assert not DocumentConfig.objects.filter(league=league).exists()
    # So the standard set-up still creates the poster with its published rubric.
    assert set_up_materials(league, kinds=["poster"]) == 1
    poster = DocumentConfig.objects.get(league=league, kind="poster")
    assert poster.review_blocks.exists()
