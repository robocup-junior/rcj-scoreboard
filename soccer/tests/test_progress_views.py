"""Tests for the stage progress view (#49)."""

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


def _editor_client(client, tournament):
    """Log a freshly-built editor in; return (client, user)."""
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    client.force_login(user)
    return client, user


def _progress_url(tournament, league, stage):
    return reverse(
        "soccer:stage_progress",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestProgressViewResolves:
    def test_editor_gets_200(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200


class TestProgressViewPermissions:
    """Mirrors EditorRequiredMixin contract (core.mixins)."""

    def _setup(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_editor_gets_200(self, client):
        t, league, stage = self._setup()
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200

    def test_host_gets_200(self, client):
        t, league, stage = self._setup()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client.force_login(user)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200

    def test_anon_private_gets_404(self, client):
        # _RoleGuardedMixin runs visibility FIRST: private + anon → 404.
        t, league, stage = self._setup()
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        # Public tournament: visibility passes; anon lacks auth → login redirect.
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 403

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=False)
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        stage_under_a = StageFactory(league=league_a)
        client, _ = _editor_client(client, t)
        url = reverse(
            "soccer:stage_progress",
            kwargs={
                "slug": t.slug,
                "abbrev": league_b.abbrev,
                "pk": stage_under_a.pk,
            },
        )
        resp = client.get(url)
        assert resp.status_code == 404
