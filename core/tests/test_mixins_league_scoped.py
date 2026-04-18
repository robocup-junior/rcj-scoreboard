"""Tests for _LeagueScopedMixin (issue #11).

The mixin adds a `get_league()` helper that resolves self.league from
the URL kwarg (case-insensitively, to match League.abbrev's
Upper()-based unique constraint). It assumes self.tournament is
already set by a containing visibility mixin; the concrete views
combine it with PublicOrMemberMixin or HostRequiredMixin.
"""

import pytest
from django.http import Http404
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


class _TestView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """Concrete view stack mirroring how real views compose the mixin."""

    template_name = "home.html"  # any existing template; not exercised


def _build(request_factory, tournament, abbrev_kwarg):
    view = _TestView()
    view.request = request_factory.get("/")
    view.request.user = type("Anon", (), {"is_authenticated": False})()
    view.kwargs = {"slug": tournament.slug, "abbrev": abbrev_kwarg}
    view.tournament = tournament
    return view


def test_get_league_resolves_exact_abbrev(rf):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "IR")
    assert view.get_league().pk == league.pk


def test_get_league_resolves_lowercase_abbrev_as_upper(rf):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "ir")
    assert view.get_league().pk == league.pk


def test_get_league_404s_on_unknown_abbrev(rf):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "NOPE")
    with pytest.raises(Http404):
        view.get_league()


def test_get_league_404s_on_cross_tournament_abbrev(rf):
    """A league's abbrev is only unique within its tournament. Resolving
    by abbrev from a different tournament must 404, not leak the league.
    """
    t1 = TournamentFactory(is_public=True)
    t2 = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t2, abbrev="IR")  # exists, but in t2
    view = _build(rf, t1, "IR")
    with pytest.raises(Http404):
        view.get_league()


def test_get_league_caches_result(rf):
    """Repeated calls return the same object without re-querying."""
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    view = _build(rf, t, "IR")
    first = view.get_league()
    second = view.get_league()
    assert first is second
