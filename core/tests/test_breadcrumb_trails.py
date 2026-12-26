"""One breadcrumb trail on every page: Tournament / [Sport] / League / Stage / Page, each part
only where the page sits in it, drawn by the topbar (never a second in-page trail)."""

import pytest
from django.urls import reverse

from core.tests.factories import StageFactory
from rescue.constants import RESCUE_APP_LABEL
from rescue.tests.views_helpers import _rescue_league

pytestmark = pytest.mark.django_db


def _kw(league, **extra):
    return {"slug": league.tournament.slug, "abbrev": league.abbrev, **extra}


def _check(client, url, labels, page=None):
    """The trail after "Home / <tournament>" is exactly ``labels``; ``page`` ends it, in the topbar."""
    response = client.get(url)
    assert response.status_code == 200, url
    body = response.content.decode()
    assert 'aria-label="breadcrumb"' not in body, url
    assert [c.label for c in response.context["nav_crumbs"]] == labels, url
    topbar = body[body.index('class="topbar') : body.index("<main")] if "<main" in body else body
    for label in labels:
        assert f">{label}</" in topbar, (url, label)
    if page:
        assert f'<span class="cur">{page}</span>' in topbar, url
    return response


def test_rescue_trails_have_the_same_shape_and_its_league_page_links_no_soccer_pages(
    host_client, tournament
):
    league = _rescue_league(tournament)
    stage = StageFactory(league=league, league_app=RESCUE_APP_LABEL, stage_type="line")
    sport, lg, st = "Rescue", league.abbrev, stage.name
    response = _check(
        host_client, reverse("tournament:league_detail", kwargs=_kw(league)), [sport, lg]
    )
    _check(
        host_client, reverse("rescue:stage_create", kwargs=_kw(league)), [sport, lg], "New stage"
    )
    _check(
        host_client, reverse("rescue:stage_runs", kwargs=_kw(league, pk=stage.pk)), [sport, lg, st]
    )
    page = response.content.decode().split("<main", 1)[1]  # the sidebar links Fields & rooms
    assert reverse("rescue:stage", kwargs=_kw(league, pk=stage.pk)) in page
    assert reverse("tournament:entry_list", kwargs=_kw(league, pk=stage.pk)) not in page
    # Only the rescue-scoped Fields & rooms link, never the soccer venues page.
    assert f'href="{reverse("tournament:locations", kwargs={"slug": tournament.slug})}"' not in page
