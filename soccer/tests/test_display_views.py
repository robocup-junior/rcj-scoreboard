import datetime as dt
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from soccer.views.display import (
    FLAT_LIMIT,
    PER_FIELD_LIMIT,
    group_by_field,
    partition_now_playing,
    upcoming_matches,
)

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


@pytest.mark.sweep
def test_private_tournament_leaks_nothing_to_anonymous(client, tournament, stage):
    home = TeamFactory(league=stage.league, name="Secret Home")
    at(60, stage=stage, home_team=home, away_team=TeamFactory(league=stage.league, name="Away"))
    for url in (display_url(tournament), league_display_url(stage.league)):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"] == f"/accounts/login/?next={url}"
        assert b"Secret" not in response.content
        assert tournament.name.encode() not in response.content


@pytest.mark.sweep
def test_private_tournament_visible_to_members(host_client, scorer_client, tournament, stage):
    at(60, stage=stage, home_team=TeamFactory(league=stage.league, name="Members Only"))
    for member in (host_client, scorer_client):
        response = member.get(display_url(tournament))
        assert response.status_code == 200
        assert b"Members Only" in response.content


@pytest.mark.sweep
def test_unknown_tournament_signs_in_and_foreign_league_404s(client, public_tournament):
    gone = reverse("soccer:next_matches", kwargs={"slug": "nope"})
    response = client.get(gone)
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={gone}"
    other = LeagueFactory()
    foreign = reverse(
        "soccer:league_next_matches",
        kwargs={"slug": public_tournament.slug, "abbrev": other.abbrev},
    )
    assert client.get(foreign).status_code == 404
    unknown = reverse(
        "soccer:league_next_matches", kwargs={"slug": public_tournament.slug, "abbrev": "ZZZ"}
    )
    assert client.get(unknown).status_code == 404


@pytest.mark.sweep
def test_display_selection_helpers(tournament, league, stage):
    future = at(60, stage=stage)
    at(60, stage=stage, status=Match.Status.CANCELLED)
    at(60, stage=stage, is_bye=True, away_team=None)
    MatchFactory(stage=stage, scheduled_start=None)
    other_league = LeagueFactory(tournament=tournament)
    other = at(60, stage=StageFactory(league=other_league))
    foreign = at(60)
    assert list(upcoming_matches(tournament)) == [future, other]
    assert list(upcoming_matches(tournament, league)) == [future]
    assert foreign not in upcoming_matches(tournament)

    live = at(-5, stage=stage, duration=25 * MIN)
    later = at(60, stage=stage)
    overdue = at(-180, stage=stage, duration=25 * MIN)
    now_playing, upcoming = partition_now_playing([live, later, overdue], timezone.now())
    assert (now_playing, upcoming) == ([live], [later])

    # Live at minute 20: inside the 25-minute template default, past a 15-minute guess.
    unset = at(-20, stage=stage, duration=None)
    # New matches get a duration at creation; legacy rows may still be null.
    unset.duration = None
    unset.save()
    assert partition_now_playing([unset], timezone.now()) == ([unset], [])
    template = tournament.schedule_template
    template.default_match_duration = 12 * MIN
    template.default_period_duration = 5 * MIN
    template.default_half_time_duration = 2 * MIN
    template.save()
    unset = Match.objects.get(pk=unset.pk)
    assert partition_now_playing([unset], timezone.now()) == ([], [])

    v1 = FieldFactory(tournament=tournament, name="Field 01", short_name="F01")
    v2 = FieldFactory(tournament=tournament, name="Field 02", short_name="F02")
    b = at(10, stage=stage, field=v2)
    busy = [at(10 + i, stage=stage, field=v1) for i in range(3)]
    c = at(10, stage=stage, field=None)
    groups = group_by_field([b, *busy, c], limit=2)
    assert groups == [(v1, busy[:2]), (v2, [b]), (None, [c])]
    fields = [FieldFactory(tournament=tournament, name=f"Field {n}") for n in (10, 9)]
    rows = [at(10, stage=stage, field=field) for field in fields]
    assert [field.name for field, _rows in group_by_field(rows, limit=2)] == ["Field 9", "Field 10"]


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


@pytest.mark.sweep
def test_row_limit_depends_on_field_count(client, public_tournament, stage):
    field = FieldFactory(tournament=public_tournament)
    for i in range(FLAT_LIMIT + 3):
        at(10 + i, stage=stage, field=field)
    ((_, rows),) = client.get(display_url(public_tournament)).context["field_groups"]
    assert len(rows) == FLAT_LIMIT

    other = FieldFactory(tournament=public_tournament)
    at(10, stage=stage, field=other)
    groups = client.get(display_url(public_tournament)).context["field_groups"]
    assert max(len(rows) for _, rows in groups) == PER_FIELD_LIMIT
