import datetime as dt
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

MIN = dt.timedelta(minutes=1)


def display_url(tournament):
    return reverse("soccer:next_matches", kwargs={"slug": tournament.slug})


def league_display_url(league):
    return reverse(
        "soccer:league_next_matches",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def at(minutes, **kwargs):
    return MatchFactory(scheduled_start=timezone.now() + minutes * MIN, **kwargs)


def test_view_groups_now_playing_by_field_and_scopes_a_league(
    client, public_tournament, league, stage
):
    v1 = FieldFactory(tournament=public_tournament, name="Field 01", short_name="F01")
    v2 = FieldFactory(tournament=public_tournament, name="Field 02", short_name="F02")
    live = at(-5, stage=stage, field=v1, duration=25 * MIN)
    mine = at(30, stage=stage, field=v1)
    at(30, stage=stage, field=v2)
    theirs = at(30, stage=StageFactory(league=LeagueFactory(tournament=public_tournament)))

    ctx = client.get(display_url(public_tournament)).context
    assert ctx["now_playing"] == [live]
    assert ctx["multi_field"] is True
    assert [field for field, _ in ctx["field_groups"]] == [v1, v2, None]
    assert ctx["league"] is None

    ctx = client.get(league_display_url(league)).context
    rows = [m for _, group in ctx["field_groups"] for m in group]
    assert mine in rows
    assert theirs not in rows
    assert ctx["league"] == league

    public_tournament.timezone = "Asia/Tokyo"
    public_tournament.save()
    tokyo = zoneinfo.ZoneInfo("Asia/Tokyo")
    start = (timezone.now().astimezone(tokyo) + dt.timedelta(days=1)).replace(
        hour=9, minute=30, second=0, microsecond=0
    )
    MatchFactory(stage=stage, scheduled_start=start)
    assert "09:30" in client.get(display_url(public_tournament)).content.decode()
