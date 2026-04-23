"""Tests for the advance-stage flow (#51)."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _host_client(client, tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return client, user


def _preview_url(tournament, league, stage):
    return reverse(
        "soccer:advance_preview",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _confirm_url(tournament, league, stage):
    return reverse(
        "soccer:advance_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _report_url(tournament, league, stage):
    return reverse(
        "soccer:advance_report",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestAdvanceUrlsResolve:
    def test_preview_url_resolves_to_200_for_host(self, client):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _host_client(client, t)
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_report_url_resolves_to_200_for_host(self, client):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _host_client(client, t)
        assert client.get(_report_url(t, league, stage)).status_code == 200
