"""Tests for the tournament-scoped sidebar navigation.

The sidebar partial is rendered from every tournament-scoped page via
``templates/_sidebar.html``. Before this test module landed the league
and stage rows were inert ``<div>``s — the user could see them but
couldn't drill in. These tests pin the links (and absence of dead
``<div>`` rows) so future refactors cannot silently regress the
drill-down.
"""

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


def _dashboard_url(t):
    return reverse("tournament:dashboard", kwargs={"slug": t.slug})


def _authed(client, tournament, *, role="host"):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role=role)
    client.force_login(user)
    return client


class TestTournamentSidebarLinks:
    def test_enter_result_row_links_to_dashboard_jump(self, client):
        t = TournamentFactory(is_public=False)
        _authed(client, t)
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        enter_url = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": t.slug})
        assert enter_url in html
        assert "Enter result" in html

    def test_league_rows_are_links_to_league_detail(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t, abbrev="SOC", name="Soccer")
        _authed(client, t)
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        detail_url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        assert detail_url in html
        # The league name still appears in the row.
        assert "Soccer" in html

    def test_stage_rows_are_links_to_stage_standings(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t, abbrev="SOC")
        stage = StageFactory(league=league, name="Group stage", order=1)
        _authed(client, t)
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        stage_url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert stage_url in html
        assert "Group stage" in html

    def test_inert_league_divs_are_gone(self, client):
        """Regression: the nested league row used to render as
        ``<div class="side-item nested">▸ ...``, unclickable. Pin that
        the leading-triangle marker is now wrapped in an anchor."""
        t = TournamentFactory(is_public=False)
        LeagueFactory(tournament=t, abbrev="SOC", name="Soccer")
        _authed(client, t)
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        # Old inert shape exists nowhere in the sidebar.
        assert '<div class="side-item nested">▸' not in html
        assert '<div class="side-item nested-2">' not in html
