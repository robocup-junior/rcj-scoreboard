"""One breadcrumb trail on every page: Tournament / [Sport] / League / Stage / Page, each part
only where the page sits in it, drawn by the topbar (never a second in-page trail)."""

import pytest
from django.urls import reverse

from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from rescue.constants import RESCUE_APP_LABEL
from rescue.tests.views_helpers import _rescue_league

pytestmark = pytest.mark.django_db


def _kw(league, **extra):
    return {"slug": league.tournament.slug, "abbrev": league.abbrev, **extra}


def _trail(response):
    assert response.status_code == 200
    assert b'aria-label="breadcrumb"' not in response.content
    return [c.label for c in response.context["nav_crumbs"]], response.context.get("page_crumb")


def test_trails_follow_tournament_sport_league_stage_page(host_client, league, stage):
    team = TeamFactory(league=league)
    entry = StageEntryFactory(stage=stage, team=team)
    pages = {
        "league page": (reverse("tournament:league_detail", kwargs=_kw(league)), [league.abbrev]),
        "new team": (reverse("tournament:team_create", kwargs=_kw(league)), [league.abbrev]),
        "edit team": (
            reverse("tournament:team_edit", kwargs=_kw(league, pk=team.pk)),
            [league.abbrev],
        ),
        "delete team": (
            reverse("tournament:team_delete", kwargs=_kw(league, pk=team.pk)),
            [league.abbrev],
        ),
        "stage fixtures": (
            reverse("tournament:entry_list", kwargs=_kw(league, pk=stage.pk)),
            [league.abbrev, stage.name],
        ),
        "withdraw entry": (
            reverse("tournament:entry_withdraw", kwargs=_kw(league, pk=stage.pk, eid=entry.pk)),
            [league.abbrev, stage.name],
        ),
    }
    for name, (url, tail) in pages.items():
        labels, page = _trail(host_client.get(url))
        assert labels[-len(tail) :] == tail, name
        # Nothing between the sport and the league but a tool; the stage only on stage pages.
        assert (stage.name in labels) == (len(tail) == 2), name
        assert labels.count(league.abbrev) == 1, name
        if name in {"new team", "edit team", "delete team", "withdraw entry"}:
            assert page, name


def test_rescue_league_page_links_no_soccer_entry_or_venue_pages(host_client, tournament):
    league = _rescue_league(tournament)
    stage = StageFactory(league=league, league_app=RESCUE_APP_LABEL, stage_type="line")
    page = host_client.get(reverse("tournament:league_detail", kwargs=_kw(league))).content.decode()
    page = page.split("<main", 1)[1]  # the sidebar links Fields & rooms on every page
    assert reverse("rescue:stage", kwargs=_kw(league, pk=stage.pk)) in page
    assert reverse("tournament:entry_list", kwargs=_kw(league, pk=stage.pk)) not in page
    # Only the rescue-scoped Fields & rooms link, never the soccer venues page.
    assert f'href="{reverse("tournament:locations", kwargs={"slug": tournament.slug})}"' not in page
