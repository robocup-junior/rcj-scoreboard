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


class TestAdvancePermissions:
    def _private(self):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_host_gets_200_preview(self, client):
        t, league, stage = self._private()
        client, _ = _host_client(client, t)
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_host_gets_200_report(self, client):
        t, league, stage = self._private()
        client, _ = _host_client(client, t)
        assert client.get(_report_url(t, league, stage)).status_code == 200

    def test_editor_gets_403_preview(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_confirm(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.post(_confirm_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_report(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_report_url(t, league, stage)).status_code == 403

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_anon_private_gets_404(self, client):
        t, league, stage = self._private()
        assert client.get(_preview_url(t, league, stage)).status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_preview_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        stage_under_a = StageFactory(league=league_a)
        client, _ = _host_client(client, t)
        url = reverse(
            "soccer:advance_preview",
            kwargs={"slug": t.slug, "abbrev": league_b.abbrev, "pk": stage_under_a.pk},
        )
        assert client.get(url).status_code == 404

    def test_confirm_rejects_get(self, client):
        t, league, stage = self._private()
        client, _ = _host_client(client, t)
        assert client.get(_confirm_url(t, league, stage)).status_code == 405
