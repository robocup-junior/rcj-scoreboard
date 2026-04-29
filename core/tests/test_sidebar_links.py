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
    def test_enter_result_row_links_to_results_entry_grid(self, client):
        """The row labelled 'Enter result' must point at the GET
        results-entry grid (``soccer:results_entry``), not at the
        POST-only ``dashboard_jump_to_match`` form target — the
        latter 405s on a GET and is a form action, not a landing.
        """
        t = TournamentFactory(is_public=False)
        _authed(client, t)
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        grid_url = reverse("soccer:results_entry", kwargs={"slug": t.slug})
        assert grid_url in html
        assert "Enter result" in html
        # And the POST-only form target is NOT used as the sidebar href
        # (it would 405 on click). The URL may still appear elsewhere
        # on the page as a form action, but not as a sidebar href.
        jump_url = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": t.slug})
        assert f'href="{jump_url}"' not in html

    def test_enter_result_row_hidden_for_viewer(self, client):
        """``soccer:results_entry`` is editor/host-only. A public
        viewer (anon on a public tournament, or authed non-member)
        must not see the row — clicking would 403. Gated on
        ``nav_can_enter_results`` from core.context_processors.
        """
        t = TournamentFactory(is_public=True)
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        grid_url = reverse("soccer:results_entry", kwargs={"slug": t.slug})
        assert grid_url not in html
        assert "Enter result" not in html

    def test_enter_result_row_visible_for_editor(self, client):
        t = TournamentFactory(is_public=True)
        _authed(client, t, role="editor")
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        grid_url = reverse("soccer:results_entry", kwargs={"slug": t.slug})
        assert grid_url in html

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

    def test_stage_rows_link_host_to_progress(self, client):
        # Hosts (and editors) land on Progress -- the operational
        # dashboard. The sidebar's per-stage link is role-aware:
        # nav_can_enter_results=True -> Progress, else Standings.
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t, abbrev="SOC")
        stage = StageFactory(league=league, name="Group stage", order=1)
        _authed(client, t)  # default role="host"
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        progress_url = reverse(
            "soccer:stage_progress",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert progress_url in html
        assert "Group stage" in html

    def test_stage_rows_link_viewer_to_standings(self, client):
        # Viewers (no membership on a public tournament) cannot reach
        # Progress (it is EditorRequiredMixin -> 403). The sidebar
        # routes them to Standings instead so the link they see
        # actually works.
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t, abbrev="SOC")
        stage = StageFactory(league=league, name="Group stage", order=1)
        client.force_login(UserFactory())  # no membership = viewer
        resp = client.get(_dashboard_url(t))
        html = resp.content.decode()
        standings_url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        progress_url = reverse(
            "soccer:stage_progress",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert standings_url in html
        # Critical: viewers must NOT get linked to Progress (would 403).
        assert progress_url not in html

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
