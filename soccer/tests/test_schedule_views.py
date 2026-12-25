"""Public tournament-wide schedule: filters, day grouping, privacy and query count."""

import datetime as dt
import re
import zoneinfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from soccer.tests.publish_changes_helpers import publish_changes

pytestmark = pytest.mark.django_db

AUCKLAND = zoneinfo.ZoneInfo("Pacific/Auckland")


def schedule_url(tournament, **params):
    url = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    return url


def get_html(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def local(day, hour, minute=0):
    return dt.datetime(2026, 6, day, hour, minute, tzinfo=AUCKLAND)


def _public_tournament(tournament):
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    return tournament


def _auckland(public_tournament):
    public_tournament.timezone = "Pacific/Auckland"
    public_tournament.save(update_fields=["timezone"])
    return public_tournament


@pytest.fixture
def auckland(public_tournament):
    return _auckland(public_tournament)


def _private_tournament_signs_in_anonymous_and_leaks_nothing(client, tournament, stage):
    MatchFactory(stage=stage, home_team=TeamFactory(league=stage.league, name="Secret Home"))
    response = client.get(schedule_url(tournament))
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={schedule_url(tournament)}"
    assert b"Secret" not in response.content
    assert tournament.name.encode() not in response.content


@pytest.mark.sweep
@pytest.mark.audit_unlogged("test setup: a reported result skips the write path")
def test_row_shows_code_teams_kickoff_field_referees_and_score(client, auckland, stage):
    stage.name = "Group Alpha"
    stage.save(update_fields=["name"])
    field = FieldFactory(tournament=auckland, name="Field 07", short_name="F07")
    match = MatchFactory(
        stage=stage,
        code="IR-7",
        scheduled_start=local(12, 9, 30),
        field=field,
        home_team=TeamFactory(league=stage.league, name="Home Bots"),
        away_team=TeamFactory(league=stage.league, name="Away Bots"),
    )
    MatchRefereeFactory(
        match=match,
        referee=RefereeFactory(
            tournament=auckland, person__first_name="Ada", person__last_name="Ng"
        ),
    )
    MatchRefereeFactory(
        match=match,
        referee=RefereeFactory(
            tournament=auckland, person__first_name="Bo", person__last_name="Li"
        ),
        role="assistant",
    )
    # Past the referee checks: the reported-result invariants are not under test here.
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=3, away_goals=1
    )

    html = get_html(client, schedule_url(auckland))
    # Kickoffs carry the zone suffix so a printout is unambiguous (NZST in June).
    for text in ("IR-7", "Home Bots", "Away Bots", "09:30 NZST", "Field 07", "Completed"):
        assert text in html
    assert "3\N{EN DASH}1" in html
    assert re.search(r"Ada Ng \(Main\),\s*Bo Li \(Assistant\)", html)
    assert re.search(
        rf'data-label="League"><span><span class="pill mute">{stage.league.abbrev}</span>'
        r'\s*<span class="text-muted">Group Alpha</span>',
        html,
    )


def _referees_are_listed_main_then_assistant_then_reserve(client, public_tournament, stage):
    match = MatchFactory(stage=stage, scheduled_start=local(12, 9))
    # Created reserve-first so referee-id order would be the reverse of role order.
    for role, name in (("reserve", "Rae"), ("assistant", "Asa"), ("main", "Max")):
        referee = RefereeFactory(
            tournament=public_tournament, person__first_name=name, person__last_name="Ref"
        )
        MatchRefereeFactory(match=match, referee=referee, role=role)

    html = get_html(client, schedule_url(public_tournament))
    assert re.search(r"Max Ref \(Main\),\s*Asa Ref \(Assistant\),\s*Rae Ref \(Reserve\)", html)


@pytest.mark.audit_unlogged("test setup: an invalid zone the form would reject")
def test_invalid_tournament_timezone_falls_back_to_utc(client, public_tournament, stage):
    type(public_tournament).objects.filter(pk=public_tournament.pk).update(
        timezone="Not/A/Real/Zone"
    )
    MatchFactory(
        stage=stage, code="IR-UTC", scheduled_start=dt.datetime(2026, 6, 12, 9, tzinfo=dt.UTC)
    )
    html = get_html(client, schedule_url(public_tournament))
    assert "IR-UTC" in html and "09:00" in html


def _placeholders_and_missing_fields(client, public_tournament, stage):
    MatchFactory(
        stage=stage,
        home_team=None,
        away_team=None,
        home_placeholder="Winner A",
        away_placeholder="Winner B",
    )
    html = get_html(client, schedule_url(public_tournament))
    assert "Winner A" in html and "Winner B" in html
    assert "No kickoff" in html


def _byes_and_other_tournaments_are_left_out(client, public_tournament, stage):
    MatchFactory(stage=stage, is_bye=True, away_team=None, code="BYE-1")
    MatchFactory(code="FOREIGN-1")
    other_league = LeagueFactory(tournament=public_tournament, abbrev="VIS")
    MatchFactory(stage=StageFactory(league=other_league), code="VIS-1")
    html = get_html(client, schedule_url(public_tournament))
    assert "VIS-1" in html
    assert "BYE-1" not in html
    assert "FOREIGN-1" not in html


def _groups_by_tournament_local_day_with_unscheduled_last(client, auckland, stage):
    # 23:30 local on the 12th is already the 12th in UTC; 00:30 local on the 13th is the 12th in UTC.
    MatchFactory(stage=stage, code="LATE", scheduled_start=local(12, 23, 30))
    MatchFactory(stage=stage, code="EARLY", scheduled_start=local(13, 0, 30))
    MatchFactory(stage=stage, code="FIRST", scheduled_start=local(12, 9))
    MatchFactory(stage=stage, code="TBD-1", scheduled_start=None)

    html = get_html(client, schedule_url(auckland))
    heads = re.findall(r'class="panel-title schedule-day">\s*([^<]+?)\s*<', html)
    assert heads == ["Friday 12 June", "Saturday 13 June", "Time to be scheduled"]
    positions = [html.index(code) for code in ("FIRST", "LATE", "EARLY", "TBD-1")]
    assert positions == sorted(positions)
    assert "00:30" in html and "23:30" in html


def test_schedule_filters(client, client_for, auckland, stage):
    """One world of four matches in two leagues and two fields; each filter is a request."""
    vis = StageFactory(league=LeagueFactory(tournament=auckland, abbrev="VIS"))
    f1 = FieldFactory(tournament=auckland, name="Field 01", short_name="F01")
    f2 = FieldFactory(tournament=auckland, name="Field 02", short_name="F02")
    MatchFactory(stage=stage, code="IR-D1", scheduled_start=local(12, 9), field=f1)
    MatchFactory(stage=stage, code="IR-D2", scheduled_start=local(13, 9), field=f2)
    MatchFactory(stage=vis, code="VIS-D1", scheduled_start=local(12, 10), field=f2)
    MatchFactory(stage=vis, code="VIS-TBD", scheduled_start=None)
    codes = ("IR-D1", "IR-D2", "VIS-D1", "VIS-TBD")

    def shown(client, url):
        html = get_html(client, url)
        return {code for code in codes if code in html}

    assert shown(client, schedule_url(auckland, league="VIS")) == {"VIS-D1", "VIS-TBD"}
    assert shown(client, schedule_url(auckland, field=f2.pk)) == {"IR-D2", "VIS-D1"}
    # The day follows the tournament's time zone.
    assert shown(client, schedule_url(auckland, date="2026-06-12")) == {"IR-D1", "VIS-D1"}
    url = schedule_url(auckland, league="IR", date="2026-06-13", field=f2.pk)
    assert shown(client, url) == {"IR-D2"}
    for params in [{"date": "junk"}, {"field": "x"}, {"date": "all"}, {"date": "9999-12-31"}]:
        assert shown(client, schedule_url(auckland, **params)) == set(codes), params
    html = get_html(client, schedule_url(auckland, league="VIS", date="2026-06-13"))
    assert "No matches match these filters." in html
    # The bar counts, and remembers a member's choice only.
    html = get_html(client, schedule_url(auckland, league="VIS"))
    assert "2 of 4 matches" in html and "Clear filters" in html
    assert shown(client, schedule_url(auckland)) == set(codes)
    viewer = client_for("viewer")
    get_html(viewer, schedule_url(auckland, league="VIS"))
    html = get_html(viewer, schedule_url(auckland))
    assert "Showing your saved filter" in html
    assert {code for code in codes if code in html} == {"VIS-D1", "VIS-TBD"}
    # The pick lists tick the active options.
    html = get_html(client, schedule_url(auckland, league="VIS", date="2026-06-13", field=f1.pk))

    def ticked(name, value):
        tag = re.search(rf'<input[^>]*name="{name}"[^>]*value="{value}"[^>]*>', html)
        assert tag, (name, value)
        return " checked" in tag.group(0)

    assert ticked("league", "VIS") and not ticked("league", auckland.leagues.first().abbrev)
    assert ticked("field", f1.pk) and not ticked("field", f2.pk)
    assert re.search(r'<input[^>]*name="date"[^>]*value="2026-06-13"', html)
    # Several leagues and fields combine.
    assert shown(client, schedule_url(auckland) + f"?field={f1.pk}&field={f2.pk}&league=VIS") == {
        "VIS-D1"
    }
    ir = auckland.leagues.exclude(abbrev="VIS").get().abbrev
    assert shown(client, schedule_url(auckland) + f"?league={ir}&league=VIS&field={f2.pk}") == {
        "IR-D2",
        "VIS-D1",
    }


def _empty_tournament(client, public_tournament):
    assert "No matches scheduled yet." in get_html(client, schedule_url(public_tournament))


def _never_renders_member_pii_or_referee_private_fields(client, public_tournament, stage):
    team = TeamFactory(
        league=stage.league,
        name="Visible Team",
        mentor_name="Mentor Secret",
        mentor_email="mentor@secret.test",
        members="Minor Secret",
    )
    match = MatchFactory(stage=stage, home_team=team, scheduled_start=local(12, 9))
    referee = RefereeFactory(
        tournament=public_tournament,
        person__first_name="Ref",
        person__last_name="Public",
        person__notes="Note Secret",
    )
    RefereeTeamConflictFactory(referee=referee, team=TeamFactory(league=stage.league), reason="Why")
    MatchRefereeFactory(match=match, referee=referee)

    html = get_html(client, schedule_url(public_tournament))
    assert "Visible Team" in html and "Ref Public" in html
    for secret in ("Mentor Secret", "mentor@secret.test", "Minor Secret", "Note Secret"):
        assert secret not in html
    assert "availab" not in html.lower()
    assert "conflict" not in html.lower()


def _match_code_links_to_edit_only_for_scorers(client_for, public_tournament, stage, role, linked):
    match = MatchFactory(stage=stage, code="IR-9")
    edit = reverse(
        "soccer:match_edit", kwargs={"slug": public_tournament.slug, "number": match.number}
    )
    assert (edit in get_html(client_for(role), schedule_url(public_tournament))) is linked


def _schedule_settings_button_only_for_tournament_settings(
    client_for, public_tournament, role, shown
):
    settings_url = reverse("tournament:schedule_settings", kwargs={"slug": public_tournament.slug})
    assert (settings_url in get_html(client_for(role), schedule_url(public_tournament))) is shown


def _query_count_does_not_grow_per_match(client, auckland, stage):
    def add_match(i):
        field = FieldFactory(tournament=auckland)
        match = MatchFactory(stage=stage, scheduled_start=local(12 + i % 2, 9 + i), field=field)
        MatchRefereeFactory(match=match, referee=RefereeFactory(tournament=auckland))

    add_match(0)
    url = schedule_url(auckland)
    with CaptureQueriesContext(connection) as one:
        client.get(url)
    for i in range(1, 6):
        add_match(i)
    with CaptureQueriesContext(connection) as many:
        client.get(url)
    assert len(many) == len(one)


def _the_dashboard_shows_the_calendar_instead_of_the_schedule_link(client, public_tournament):
    dashboard = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    html = get_html(client, dashboard)
    assert 'id="tournament-calendar"' in html
    assert f'href="{schedule_url(public_tournament)}"' not in html


def _soccer_tools_link_to_schedule_and_mark_it_active(client_for, public_tournament, stage):
    # The leagues tree is for the committee and up; the others reach the page from a league
    # page's Up next.
    html = get_html(client_for("soccer.committee"), schedule_url(public_tournament))
    assert re.search(
        rf'class="side-tool active" href="{re.escape(schedule_url(public_tournament))}"', html
    )


def _league_up_next_links_to_its_filtered_schedule(client, public_tournament, stage):
    # Still to start: "Up next" leaves out a match whose start has passed.
    MatchFactory(stage=stage, scheduled_start=dt.datetime.now(dt.UTC) + dt.timedelta(days=1))
    league = stage.league
    url = reverse(
        "tournament:league_detail", kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev}
    )
    assert f'href="{schedule_url(public_tournament, league=league.abbrev)}"' in get_html(
        client, url
    )


def _offers_only_soccer_leagues_and_names_the_page_once(client, public_tournament, stage):
    MatchFactory(stage=stage, code="SO-1")
    LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    html = get_html(client, schedule_url(public_tournament, league="RL"))
    assert 'value="RL"' not in html and f'value="{stage.league.abbrev}"' in html
    assert "SO-1" in html  # the foreign league is ignored, not an empty filter
    assert html.count('<span class="cur">Schedule</span>') == 1


def _heading_names_the_active_filters_for_print(client, auckland, stage):
    field = FieldFactory(tournament=auckland, name="Field 05", short_name="F05")
    MatchFactory(stage=stage, scheduled_start=local(12, 9), field=field)
    url = schedule_url(auckland, league="IR", date="2026-06-12", field=field.pk)
    heading = re.search(r"<h1>(.*?)</h1>", get_html(client, url), re.DOTALL).group(1)
    for text in (auckland.name, "IR", "Fri 12 Jun", "Field 05"):
        assert text in heading


# --- Publishing (soccer.publish.snapshot): the public sees published matches, as published ----------


def _internal_matches_are_for_schedule_editors_only(client_for, public_tournament, stage):
    MatchFactory(stage=stage, code="PUB-1", scheduled_start=local(12, 9))
    MatchFactory(stage=stage, code="INT-1", scheduled_start=local(12, 10), visibility="internal")
    url = schedule_url(public_tournament)
    for role in ("anon", "viewer", "referee"):
        html = get_html(client_for(role), url)
        assert "PUB-1" in html and "INT-1" not in html, role
        assert 'data-publish-state="internal"' not in html, role
    html = get_html(client_for("host"), url)
    assert "INT-1" in html
    assert html.count('data-publish-state="internal"') == 1


def _unpublished_move_does_not_leak_into_rows_or_filters(client_for, auckland, stage, monkeypatch):
    old_field = FieldFactory(tournament=auckland, name="Field Old")
    new_field = FieldFactory(tournament=auckland, name="Field New")
    match = MatchFactory(stage=stage, code="MOVED", scheduled_start=local(12, 9), field=old_field)
    publishing.set_visibility(auckland, [match.pk], publishing.PUBLISH)
    match.refresh_from_db()
    match.scheduled_start, match.field = local(13, 15), new_field
    match.save()

    public = client_for("anon")
    html = get_html(public, schedule_url(auckland))
    assert "09:00" in html and "15:00" not in html
    assert "Friday 12 June" in html and "Saturday 13 June" not in html
    assert "Field Old" in " ".join(re.findall(r'<td data-label="Field">(.*?)</td>', html, re.S))
    assert "MOVED" not in get_html(public, schedule_url(auckland, date="2026-06-13"))
    assert "MOVED" not in get_html(public, schedule_url(auckland, field=new_field.pk))
    assert "MOVED" in get_html(
        public, schedule_url(auckland, date="2026-06-12", field=old_field.pk)
    )

    staff = get_html(client_for("host"), schedule_url(auckland))
    assert "15:00" in staff and "Saturday 13 June" in staff


def _unpublished_referee_swap_does_not_leak(client_for, auckland, stage):
    match = MatchFactory(stage=stage, code="REFSWAP", scheduled_start=local(12, 9))
    alpha = RefereeFactory(tournament=auckland, person__first_name="Alpha", person__last_name="Old")
    MatchRefereeFactory(match=match, referee=alpha)
    publishing.set_visibility(auckland, [match.pk], publishing.PUBLISH)
    match.match_referees.all().delete()
    MatchRefereeFactory(
        match=match,
        referee=RefereeFactory(
            tournament=auckland, person__first_name="Bravo", person__last_name="New"
        ),
    )

    public = get_html(client_for("anon"), schedule_url(auckland))
    assert "Alpha Old (Main)" in public and "Bravo New" not in public
    staff = get_html(client_for("host"), schedule_url(auckland))
    assert "Bravo New (Main)" in staff and "Alpha Old" not in staff

    publish_changes(auckland)
    public = get_html(client_for("anon"), schedule_url(auckland))
    assert "Bravo New (Main)" in public and "Alpha Old" not in public


def _hidden_placeholders_read_opponent_to_be_decided(client_for, public_tournament, stage):
    team = TeamFactory(league=stage.league, name="Known Team")
    match = MatchFactory(
        stage=stage, home_team=team, away_team=None, away_placeholder="Winner of SO#0:SF1"
    )
    publishing.set_hide_placeholders(public_tournament, [match.pk], True)
    publish_changes(public_tournament)
    html = get_html(client_for("anon"), schedule_url(public_tournament))
    assert "Known Team" in html and "Opponent to be decided" in html
    assert "SF1" not in html


@pytest.mark.sweep
def test_schedule_views_part_1(client, tournament, stage, client_for, monkeypatch):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 1 of 2.)"""
    run_variants(
        [
            _referees_are_listed_main_then_assistant_then_reserve,
            _placeholders_and_missing_fields,
            _groups_by_tournament_local_day_with_unscheduled_last,
            _empty_tournament,
            (_match_code_links_to_edit_only_for_scorers, {"role": "anon", "linked": False}),
            (_match_code_links_to_edit_only_for_scorers, {"role": "scorer", "linked": True}),
            (
                _schedule_settings_button_only_for_tournament_settings,
                {"role": "scorer", "shown": False},
            ),
            _the_dashboard_shows_the_calendar_instead_of_the_schedule_link,
            _soccer_tools_link_to_schedule_and_mark_it_active,
            _league_up_next_links_to_its_filtered_schedule,
            _heading_names_the_active_filters_for_print,
            _internal_matches_are_for_schedule_editors_only,
            _unpublished_move_does_not_leak_into_rows_or_filters,
        ],
        client=client,
        tournament=tournament,
        stage=stage,
        lazy={"public_tournament": _public_tournament, "auckland": _auckland},
        client_for=client_for,
        monkeypatch=monkeypatch,
    )


@pytest.mark.sweep
def test_schedule_views_part_2(client, tournament, stage, client_for, monkeypatch):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 2 of 2.)"""
    run_variants(
        [
            _private_tournament_signs_in_anonymous_and_leaks_nothing,
            _byes_and_other_tournaments_are_left_out,
            _never_renders_member_pii_or_referee_private_fields,
            (_match_code_links_to_edit_only_for_scorers, {"role": "viewer", "linked": False}),
            (_match_code_links_to_edit_only_for_scorers, {"role": "host", "linked": True}),
            (
                _schedule_settings_button_only_for_tournament_settings,
                {"role": "anon", "shown": False},
            ),
            (
                _schedule_settings_button_only_for_tournament_settings,
                {"role": "viewer", "shown": False},
            ),
            (
                _schedule_settings_button_only_for_tournament_settings,
                {"role": "host", "shown": True},
            ),
            _query_count_does_not_grow_per_match,
            _offers_only_soccer_leagues_and_names_the_page_once,
            _unpublished_referee_swap_does_not_leak,
            _hidden_placeholders_read_opponent_to_be_decided,
        ],
        client=client,
        tournament=tournament,
        stage=stage,
        lazy={"public_tournament": _public_tournament, "auckland": _auckland},
        client_for=client_for,
        monkeypatch=monkeypatch,
    )
