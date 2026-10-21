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


def test_url_patterns(tournament, league):
    assert display_url(tournament) == f"/t/{tournament.slug}/display/"
    assert league_display_url(league) == f"/t/{tournament.slug}/leagues/IR/display/"


@pytest.mark.parametrize(("is_public", "status"), [(True, 200), (False, 404)])
def test_anonymous_visibility(client, tournament, league, is_public, status):
    tournament.is_public = is_public
    tournament.save()
    assert client.get(display_url(tournament)).status_code == status
    assert client.get(league_display_url(league)).status_code == status


def test_private_tournament_leaks_nothing_to_anonymous(client, tournament, stage):
    home = TeamFactory(league=stage.league, name="Secret Home")
    away = TeamFactory(league=stage.league, name="Secret Away")
    at(60, stage=stage, home_team=home, away_team=away)
    for url in (display_url(tournament), league_display_url(stage.league)):
        response = client.get(url)
        assert response.status_code == 404
        assert b"Secret" not in response.content
        assert tournament.name.encode() not in response.content


def test_private_tournament_visible_to_members(host_client, editor_client, tournament, stage):
    at(60, stage=stage, home_team=TeamFactory(league=stage.league, name="Members Only"))
    for member in (host_client, editor_client):
        response = member.get(display_url(tournament))
        assert response.status_code == 200
        assert b"Members Only" in response.content


def test_unknown_tournament_or_foreign_league_404s(client, public_tournament):
    assert client.get(reverse("soccer:next_matches", kwargs={"slug": "nope"})).status_code == 404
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


def test_upcoming_matches_filters_and_scopes(tournament, league, stage):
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


def test_partition_splits_live_upcoming_and_overdue(stage):
    live = at(-5, stage=stage, duration=25 * MIN)
    later = at(60, stage=stage)
    overdue = at(-180, stage=stage, duration=25 * MIN)
    now_playing, upcoming = partition_now_playing([live, later, overdue], timezone.now())
    assert (now_playing, upcoming) == ([live], [later])


def test_null_duration_uses_the_tournament_slot_length(tournament, stage):
    # Live at minute 20: inside the 25-minute template default, past a 15-minute guess.
    unset = at(-20, stage=stage, duration=None)
    assert partition_now_playing([unset], timezone.now()) == ([unset], [])

    template = tournament.schedule_template
    template.default_match_duration = 12 * MIN
    template.default_period_duration = 5 * MIN
    template.default_half_time_duration = 2 * MIN
    template.save()
    unset = Match.objects.get(pk=unset.pk)
    assert partition_now_playing([unset], timezone.now()) == ([], [])


def test_explicit_duration_beats_the_template_default(stage):
    short = at(-20, stage=stage, duration=10 * MIN)
    assert partition_now_playing([short], timezone.now()) == ([], [])


def test_group_by_field_sorts_by_name_with_unassigned_last_and_caps_per_field(tournament, stage):
    v1 = FieldFactory(tournament=tournament, name="Field 01", short_name="F01")
    v2 = FieldFactory(tournament=tournament, name="Field 02", short_name="F02")
    b = at(10, stage=stage, field=v2)
    busy = [at(10 + i, stage=stage, field=v1) for i in range(3)]
    c = at(10, stage=stage, field=None)
    groups = group_by_field([b, *busy, c], limit=2)
    assert groups == [(v1, busy[:2]), (v2, [b]), (None, [c])]


def test_view_context_groups_now_playing_and_league_scope(client, public_tournament, league, stage):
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


def test_page_is_chromeless_and_auto_refreshes(client, public_tournament):
    html = client.get(display_url(public_tournament)).content.decode()
    assert 'http-equiv="refresh"' in html
    assert 'class="app' not in html
    assert "No matches scheduled" in html


def test_page_renders_rows_with_placeholders_and_league_pill(client, public_tournament, stage):
    field = FieldFactory(tournament=public_tournament, name="Field 01", short_name="F01")
    at(
        60,
        stage=stage,
        field=field,
        home_team=TeamFactory(league=stage.league, name="Alpha"),
        away_team=None,
        away_placeholder="Winner SF1",
    )
    html = client.get(display_url(public_tournament)).content.decode()
    assert "Alpha" in html
    assert "Winner SF1" in html
    assert "F01" in html
    assert ">IR<" in html
    league_html = client.get(league_display_url(stage.league)).content.decode()
    assert ">IR<" not in league_html


def test_times_render_in_tournament_timezone(client, public_tournament, stage):
    public_tournament.timezone = "Asia/Tokyo"
    public_tournament.save()
    tokyo = zoneinfo.ZoneInfo("Asia/Tokyo")
    start = (timezone.now().astimezone(tokyo) + dt.timedelta(days=1)).replace(
        hour=9, minute=30, second=0, microsecond=0
    )
    MatchFactory(stage=stage, scheduled_start=start)
    assert "09:30" in client.get(display_url(public_tournament)).content.decode()


def test_query_count_is_constant_with_unset_durations(
    client, public_tournament, stage, django_assert_max_num_queries
):
    def load():
        with django_assert_max_num_queries(6):
            assert client.get(display_url(public_tournament)).status_code == 200

    field = FieldFactory(tournament=public_tournament)
    at(-5, stage=stage, field=field, duration=None)
    load()
    for i in range(10):
        at(-3 - i, stage=stage, field=field, duration=None)
        at(10 + i, stage=stage, field=field)
    load()
