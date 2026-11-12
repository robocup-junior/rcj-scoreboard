"""Regression tests for the step 4 (Materials) review findings on the award ranking."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from rescue.materials import ensure_soccer_materials

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    league = LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")
    ensure_soccer_materials(league)
    return league


@pytest.fixture
def host(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    return user


def _settings_url(league):
    return reverse(
        "soccer:award_ranking_settings",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _ranking_url(league):
    return reverse(
        "soccer:award_ranking", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


# V4-8 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "post",
    [
        {"top_points": "NaN", "base": "10"},
        {"top_points": "10, Infinity", "base": "10"},
        {"top_points": "10", "base": "NaN"},
        {"top_points": "10", "base": "Infinity"},
        {"top_points": "10", "base": "1e999"},
        {"top_points": "5000", "base": "10"},
    ],
)
def test_non_finite_or_huge_ranking_points_are_refused(client, host, league, post):
    before = dict(league.tournament.award_scoring or {})
    response = client.post(_settings_url(league), post)
    assert response.status_code == 302
    league.tournament.refresh_from_db()
    assert (league.tournament.award_scoring or {}) == before


@pytest.mark.parametrize("criterion", ["interview", "sportsmanship", "community"])
@pytest.mark.parametrize("maximum", ["1000", "1000.01", "5000"])
def test_criterion_maximum_obeys_the_same_point_limit(client, host, league, criterion, maximum):
    before = dict(league.tournament.award_scoring or {})
    response = client.post(
        _settings_url(league),
        {"top_points": "10", "base": "10", f"max_{criterion}": maximum},
    )
    assert response.status_code == 302
    league.tournament.refresh_from_db()
    if maximum == "1000":
        assert league.tournament.award_scoring["maxima"][criterion] == 1000
    else:
        assert (league.tournament.award_scoring or {}) == before


# V4-11 -----------------------------------------------------------------------------------


def test_a_late_archive_refuses_the_ranking_settings(client, host, league, monkeypatch):
    from core.archive import TournamentArchived

    def refuse(*args, **kwargs):
        raise TournamentArchived(league.tournament)

    monkeypatch.setattr("core.archive.lock_tournament", refuse)
    response = client.post(_settings_url(league), {"top_points": "10, 8", "base": "20"})
    assert response.status_code == 423
    league.tournament.refresh_from_db()
    assert not league.tournament.award_scoring


# V4-12 -----------------------------------------------------------------------------------


def test_an_undisclosed_ranking_is_refused_before_it_is_computed(client, league, monkeypatch):
    league.tournament.is_public = True
    league.tournament.save()

    def boom(*args, **kwargs):
        raise AssertionError("the ranking was computed for a 404")

    monkeypatch.setattr("soccer.views.award_ranking.award_ranking", boom)
    assert client.get(_ranking_url(league)).status_code == 404


# V4-25 -----------------------------------------------------------------------------------


def test_the_empty_ranking_row_spans_every_column(client, host, league):
    import re

    html = client.get(_ranking_url(league)).content.decode()
    head = html.split("<thead>")[1].split("</thead>")[0]
    columns = len(re.findall(r"<th\b", head))
    assert f'colspan="{columns}"' in html
