"""Team events: model rules, busy time, warnings, writers and the series generator (#435)."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.db import IntegrityError, transaction

from core.archive import TournamentArchived
from core.models import TeamEvent
from core.team_events import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    audience_team_ids,
    create_series,
    delete_team_event,
    event_league_ids,
    events_overlapping,
    field_event_intervals,
    plan_series,
    save_team_event,
    set_cancelled,
    set_visibility,
    team_event_intervals,
)
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory, TournamentFactory
from soccer.tests.factories import MatchFactory, RefereeFactory

pytestmark = pytest.mark.django_db

UTC = datetime.UTC


def at(tournament, hour, minute=0, *, day=0):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    date = tournament.start_date + datetime.timedelta(days=day)
    return datetime.datetime.combine(date, datetime.time(hour, minute), tzinfo=tz)


def data(tournament, **extra):
    base = {
        "name": "Interview",
        "kind": "interview",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 10, 15),
        "place": "Room B",
        "field": None,
        "leagues": [],
        "teams": [],
        "staff_referees": [],
        "staff_users": [],
        "staff": "",
        "visibility": "draft",
        "reminder_lead_minutes": None,
    }
    return {**base, **extra}


def make(tournament, *, teams=(), leagues=(), **fields):
    defaults = {
        "name": "Interview",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 10, 15),
        "place": "Room B",
    }
    event = TeamEvent.objects.create(tournament=tournament, **{**defaults, **fields})
    event.teams.set(teams)
    event.leagues.set(leagues)
    return event


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Alpha")


# --- the model -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"ends_at": datetime.datetime(2020, 1, 1, tzinfo=UTC)}, id="ends-before"),
        pytest.param({"kind": "bogus"}, id="unknown-kind"),
        pytest.param({"visibility": "bogus"}, id="unknown-visibility"),
        pytest.param({"status": "bogus"}, id="unknown-status"),
    ],
)
def test_database_refuses_inconsistent_events(tournament, kwargs):
    with pytest.raises(IntegrityError), transaction.atomic():
        make(tournament, **kwargs)


def test_audience_is_teams_plus_league_teams_as_of_now(tournament, league, team):
    other = LeagueFactory(tournament=tournament)
    single = TeamFactory(league=other)
    event = make(tournament, teams=[single], leagues=[league])
    assert audience_team_ids(event) == {team.pk, single.pk}
    late = TeamFactory(league=league)
    assert audience_team_ids(event) == {team.pk, single.pk, late.pk}
    team.delete()
    assert audience_team_ids(event) == {single.pk, late.pk}
    assert event_league_ids(event) == {league.pk, other.pk}


# --- busy time -------------------------------------------------------------------------


def test_cancelled_events_leave_busy_time_and_drafts_still_block(tournament, team):
    draft = make(tournament, teams=[team], visibility="draft")
    spans = team_event_intervals(tournament, [team.pk])
    assert spans == {team.pk: [(draft.starts_at, draft.ends_at)]}
    set_cancelled(tournament, draft, cancelled=True)
    assert team_event_intervals(tournament, [team.pk]) == {}
    set_cancelled(tournament, draft, cancelled=False)
    assert team_event_intervals(tournament, [team.pk])


def test_window_and_team_filters_on_intervals(tournament, team, league):
    other = TeamFactory(league=league)
    make(tournament, teams=[team])
    assert team_event_intervals(tournament, [other.pk]) == {}
    assert team_event_intervals(tournament, [team.pk], start=at(tournament, 11)) == {}
    assert team_event_intervals(tournament, [team.pk], end=at(tournament, 10)) == {}
    assert team_event_intervals(tournament, [team.pk], start=at(tournament, 10, 14))
    assert set(team_event_intervals(tournament)) == {team.pk}


def test_field_intervals_only_for_events_that_hold_a_table(tournament, team):
    table = FieldFactory(tournament=tournament)
    held = make(tournament, teams=[team], field=table, place="")
    make(
        tournament,
        teams=[team],
        name="Room only",
        starts_at=at(tournament, 12),
        ends_at=at(tournament, 13),
    )
    assert field_event_intervals(tournament) == {table.pk: [(held.starts_at, held.ends_at)]}
    assert field_event_intervals(tournament, [table.pk + 1]) == {}


def test_events_overlapping_lists_events_of_those_teams(tournament, team, league):
    mine = make(tournament, leagues=[league])
    make(tournament, teams=[TeamFactory(league=LeagueFactory(tournament=tournament))])
    found = events_overlapping(tournament, [team.pk], at(tournament, 10, 5), at(tournament, 10, 6))
    assert found == [mine]
    assert not events_overlapping(
        tournament, [team.pk], at(tournament, 10, 5), at(tournament, 10, 6), exclude_pk=mine.pk
    )


def test_busy_time_query_count_does_not_grow_with_events(
    tournament, league, django_assert_max_num_queries
):
    teams = [TeamFactory(league=league) for _ in range(5)]
    for index in range(30):
        make(
            tournament,
            teams=teams[:2],
            starts_at=at(tournament, 8) + datetime.timedelta(minutes=index * 10),
            ends_at=at(tournament, 8) + datetime.timedelta(minutes=index * 10 + 5),
        )
    make(
        tournament,
        leagues=[league],
        name="Ceremony",
        starts_at=at(tournament, 15),
        ends_at=at(tournament, 16),
    )
    with django_assert_max_num_queries(4):
        spans = team_event_intervals(tournament)
    assert set(spans) == {t.pk for t in teams}


# --- the writers -----------------------------------------------------------------------


def test_save_creates_with_links_and_audits(tournament, league, team):
    referee = RefereeFactory(tournament=tournament)
    event = save_team_event(
        tournament,
        data(tournament, teams=[team], leagues=[league], staff_referees=[referee]),
    )
    assert event.visibility == "draft" and event.status == "scheduled"
    assert set(event.staff_referees.all()) == {referee}
    entries = LogEntry.objects.filter(object_pk=str(event.pk), content_type__model="teamevent")
    assert entries.filter(action=LogEntry.Action.CREATE).count() == 1
    # The links are logged too, and a team's link names the team in the entry's tags.
    assert entries.filter(action=LogEntry.Action.UPDATE).exists()


def test_save_refuses_bad_times_foreign_rows_and_empty_publish(tournament, league, team):
    foreign_team = TeamFactory(league=LeagueFactory(tournament=TournamentFactory()))
    foreign_field = FieldFactory(tournament=foreign_team.league.tournament)
    foreign_ref = RefereeFactory(tournament=foreign_team.league.tournament)
    for bad in (
        {"ends_at": at(tournament, 9)},
        {"teams": [foreign_team]},
        {"leagues": [foreign_team.league]},
        {"field": foreign_field},
        {"staff_referees": [foreign_ref]},
        {"visibility": "teams"},  # for nobody
        {"visibility": "teams", "teams": [team], "place": ""},  # nowhere
    ):
        with pytest.raises(TeamEventError):
            save_team_event(tournament, data(tournament, **bad))
    assert not TeamEvent.objects.exists()


def test_save_warns_about_a_game_a_run_and_another_event_then_confirms(
    tournament, league, stage, team
):
    from soccer.models import Match

    match = MatchFactory(
        stage=stage,
        home_team=team,
        away_team=TeamFactory(league=league),
        scheduled_start=at(tournament, 10, 5),
        status=Match.Status.SCHEDULED,
    )
    other = make(tournament, teams=[team], name="Presentation")
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, teams=[team]))
    texts = " | ".join(w.text for w in error.value.warnings)
    assert match.code in texts and "Presentation" in texts and "Alpha" in texts
    assert TeamEvent.objects.count() == 1
    saved = save_team_event(tournament, data(tournament, teams=[team]), confirm=True)
    assert saved.pk != other.pk
    logged = LogEntry.objects.filter(
        object_pk=str(saved.pk),
        content_type__model="teamevent",
        changes__has_key="confirmed_overlap",
    )
    assert logged.count() == 1


def test_an_event_is_not_warned_against_itself_and_cancelled_ones_are_silent(tournament, team):
    event = make(tournament, teams=[team])
    save_team_event(
        tournament, data(tournament, teams=[team]), event=event
    )  # same slot: no warning
    cancelled = make(tournament, teams=[team], name="Gone", status="cancelled")
    assert cancelled.status == "cancelled"
    save_team_event(tournament, data(tournament, teams=[team], name="Moved"), event=event)


def test_field_overlap_with_a_game_is_a_warning(tournament, league, stage):
    table = FieldFactory(tournament=tournament)
    MatchFactory(stage=stage, field=table, scheduled_start=at(tournament, 10, 5))
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, field=table, place=""))
    assert any(w.kind == "field_game" for w in error.value.warnings)


def test_outside_the_tournament_dates_is_a_warning(tournament):
    far = datetime.timedelta(days=40)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament,
            data(tournament, starts_at=at(tournament, 10) - far, ends_at=at(tournament, 11) - far),
        )
    assert error.value.warnings[0].kind == "outside_dates"


def test_archived_tournament_refuses_every_writer(tournament, team):
    event = make(tournament, teams=[team])
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])
    with pytest.raises(TournamentArchived):
        save_team_event(tournament, data(tournament))
    with pytest.raises(TournamentArchived):
        set_cancelled(tournament, event, cancelled=True)
    with pytest.raises(TournamentArchived):
        delete_team_event(tournament, event)
    with pytest.raises(TournamentArchived):
        set_visibility(tournament, [event], "teams")
    with pytest.raises(TournamentArchived):
        create_series(
            tournament, [team], name="x", kind="interview", start=at(tournament, 9), slot_minutes=15
        )
    event.refresh_from_db()
    assert event.status == "scheduled" and TeamEvent.objects.count() == 1


def test_set_visibility_refuses_a_batch_with_an_event_for_nobody(tournament, team):
    good = make(tournament, teams=[team])
    nobody = make(tournament, name="Nobody")
    with pytest.raises(TeamEventError):
        set_visibility(tournament, [good, nobody], "teams")
    good.refresh_from_db()
    assert good.visibility == "draft"
    set_visibility(tournament, [good], "teams")
    good.refresh_from_db()
    assert good.visibility == "teams"


# --- the series generator --------------------------------------------------------------


def test_series_of_twelve_teams_every_fifteen_minutes(tournament, league):
    teams = [TeamFactory(league=league, name=f"Team {i:02d}") for i in range(12)]
    created = create_series(
        tournament,
        teams,
        name="Interview",
        kind="interview",
        start=at(tournament, 10),
        slot_minutes=15,
    )
    assert len(created) == 12
    assert len({e.series for e in created}) == 1 and created[0].series
    assert [e.starts_at for e in created] == [
        at(tournament, 10) + datetime.timedelta(minutes=15 * i) for i in range(12)
    ]
    assert all(
        e.visibility == "draft" and e.ends_at - e.starts_at == datetime.timedelta(minutes=15)
        for e in created
    )
    assert created[3].name == "Interview: Team 03"
    assert list(created[3].teams.all()) == [teams[3]]
    creates = LogEntry.objects.filter(
        content_type__model="teamevent", action=LogEntry.Action.CREATE
    )
    assert creates.count() == 12


def test_series_with_a_busy_team_warns_and_creates_nothing_until_confirmed(
    tournament, league, team
):
    other = TeamFactory(league=league)
    make(
        tournament, teams=[other], starts_at=at(tournament, 10, 15), ends_at=at(tournament, 10, 30)
    )
    args = {
        "name": "Interview",
        "kind": "interview",
        "start": at(tournament, 10),
        "slot_minutes": 15,
    }
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        create_series(tournament, [team, other], **args)
    assert len(error.value.warnings) == 1
    assert TeamEvent.objects.count() == 1
    created = create_series(tournament, [team, other], confirm=True, **args)
    assert len(created) == 2
    flagged = LogEntry.objects.filter(
        content_type__model="teamevent", changes__has_key="confirmed_overlap"
    )
    assert flagged.count() == 1


def test_series_gap_and_dst_keep_real_minutes(league):
    tournament = TournamentFactory(
        timezone="Europe/London",
        start_date=datetime.date(2027, 3, 27),
        end_date=datetime.date(2027, 3, 29),
    )
    league = LeagueFactory(tournament=tournament)
    teams = [TeamFactory(league=league) for _ in range(3)]
    tz = zoneinfo.ZoneInfo("Europe/London")
    start = datetime.datetime(2027, 3, 28, 0, 30, tzinfo=tz)  # the clocks go forward at 01:00
    plan = plan_series(tournament, teams, start=start, slot_minutes=30, gap_minutes=0)
    assert [s.astimezone(UTC) for _, s, _ in plan.slots] == [
        datetime.datetime(2027, 3, 28, 0, 30, tzinfo=UTC),
        datetime.datetime(2027, 3, 28, 1, 0, tzinfo=UTC),
        datetime.datetime(2027, 3, 28, 1, 30, tzinfo=UTC),
    ]
    assert plan.slots[1][1].hour == 2  # local 01:00 does not exist; the second slot is 02:00 BST


def test_series_in_a_far_time_zone(league):
    tournament = TournamentFactory(timezone="Asia/Kolkata")
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    start = at(tournament, 9, 30)
    (event,) = create_series(
        tournament, [team], name="Interview", kind="interview", start=start, slot_minutes=15
    )
    assert event.starts_at == datetime.datetime.combine(
        tournament.start_date, datetime.time(4), tzinfo=UTC
    )


def test_series_refuses_nothing_to_do_and_foreign_teams(tournament):
    args = {"name": "x", "kind": "interview", "start": at(tournament, 9), "slot_minutes": 15}
    with pytest.raises(TeamEventError):
        create_series(tournament, [], **args)
    foreign = TeamFactory(league=LeagueFactory(tournament=TournamentFactory()))
    with pytest.raises(TeamEventError):
        create_series(tournament, [foreign], **args)
    with pytest.raises(TeamEventError):
        plan_series(tournament, [foreign], start=at(tournament, 9), slot_minutes=0)
