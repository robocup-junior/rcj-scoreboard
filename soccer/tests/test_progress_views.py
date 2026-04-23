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
