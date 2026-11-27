"""Team events: model rules, busy time, warnings, writers and the series generator (#435)."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.db import IntegrityError, transaction

from core.archive import TournamentArchived
from core.fields.locations import room
from core.models import TeamEvent
from core.team_events.series import create_series, plan_series
from core.team_events.service import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    audience_team_ids,
    event_league_ids,
    events_overlapping,
    field_event_intervals,
    field_event_spans,
    team_event_intervals,
)
from core.team_events.writes import (
    delete_team_event,
    publish_events,
    save_team_event,
    set_cancelled,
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
        "new_room": "Room B",
        "fields": [],
        "leagues": [],
        "teams": [],
        "staff_referees": [],
        "staff_users": [],
        "staff": "",
    }
    return {**base, **extra}


def make(tournament, *, teams=(), leagues=(), **fields):
    defaults = {
        "name": "Interview",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 10, 15),
    }
    where = fields.pop("room", "Room B")
    tables = [fields.pop("field")] if fields.get("field") else []
    fields.pop("field", None)
    if not tables and where:
        tables = [room(tournament, where)]
    event = TeamEvent.objects.create(tournament=tournament, **{**defaults, **fields})
    event.fields.set(tables)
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
    draft = make(tournament, teams=[team])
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


def test_field_intervals_only_for_events_that_hold_a_location(tournament, team):
    table = FieldFactory(tournament=tournament)
    held = make(tournament, teams=[team], field=table)
    make(
        tournament,
        teams=[team],
        name="Nowhere yet",
        room="",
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
    assert event.is_draft and event.status == "scheduled"
    assert set(event.staff_referees.all()) == {referee}
    entries = LogEntry.objects.filter(object_pk=str(event.pk), content_type__model="teamevent")
    assert entries.filter(action=LogEntry.Action.CREATE).count() == 1
    # The links are logged too, and a team's link names the team in the entry's tags.
    assert entries.filter(action=LogEntry.Action.UPDATE).exists()


def test_save_refuses_bad_times_and_foreign_rows(tournament, league, team):
    foreign_team = TeamFactory(league=LeagueFactory(tournament=TournamentFactory()))
    foreign_field = FieldFactory(tournament=foreign_team.league.tournament)
    foreign_ref = RefereeFactory(tournament=foreign_team.league.tournament)
    for bad in (
        {"ends_at": at(tournament, 9)},
        {"teams": [foreign_team]},
        {"leagues": [foreign_team.league]},
        {"fields": [foreign_field]},
        {"staff_referees": [foreign_ref]},
        {"kind": "blocked", "teams": [team], "grid_after": "restart"},  # a venue kind, one team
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
        save_team_event(tournament, data(tournament, fields=[table], new_room=""))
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
        publish_events(tournament, [event])
    with pytest.raises(TournamentArchived):
        create_series(
            tournament, [team], name="x", kind="interview", start=at(tournament, 9), slot_minutes=15
        )
    event.refresh_from_db()
    assert event.status == "scheduled" and TeamEvent.objects.count() == 1


def test_publish_refuses_a_batch_with_an_event_without_a_place(tournament, team):
    good = make(tournament, teams=[team])
    nobody = make(tournament, name="Nowhere", room="")
    with pytest.raises(TeamEventError):
        publish_events(tournament, [good, nobody])
    good.refresh_from_db()
    assert good.publish_state == "draft" and good.published_snapshot is None
    publish_events(tournament, [good])
    good.refresh_from_db()
    assert good.publish_state == "published" and good.place_label == "Room B"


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
        e.is_draft and e.ends_at - e.starts_at == datetime.timedelta(minutes=15) for e in created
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


# --- Rescue runs last their round's slot length (#435, decision 2026-10-29) ---------------


@pytest.fixture
def rescue_world(tournament):
    from core.tests.factories import StageFactory
    from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory

    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    stage = StageFactory(league=league, league_app="rescue", stage_type="rescue_line")
    team = TeamFactory(league=league, name="Rescuers")
    return {
        "league": league,
        "stage": stage,
        "team": team,
        "field": RescueFieldFactory(tournament=tournament),
        "round_factory": RescueRoundFactory,
    }


def _run(tournament, world, *, slot_minutes, start_hour=10, start_minute=0):
    from rescue.tests.factories import RescueRunFactory

    round_ = world["round_factory"](tournament=tournament, slot_minutes=slot_minutes)
    return RescueRunFactory(
        stage=world["stage"],
        team=world["team"],
        field=world["field"],
        round=round_,
        map=None,
        start_time=at(tournament, start_hour, start_minute),
    )


def _kinds(error):
    return [w.kind for w in error.value.warnings]


def test_a_rescue_run_blocks_for_its_rounds_slot_length(tournament, rescue_world):
    team = rescue_world["team"]
    _run(tournament, rescue_world, slot_minutes=30)
    # 10:20 is past the old fixed 12 minutes but inside this round's 30-minute slot.
    inside = data(
        tournament, teams=[team], starts_at=at(tournament, 10, 20), ends_at=at(tournament, 10, 35)
    )
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, inside)
    assert "team_run" in _kinds(error)
    after = data(
        tournament, teams=[team], starts_at=at(tournament, 10, 30), ends_at=at(tournament, 10, 45)
    )
    assert save_team_event(tournament, after).pk


def test_a_short_rescue_slot_does_not_warn_after_it_ends(tournament, rescue_world):
    team = rescue_world["team"]
    _run(tournament, rescue_world, slot_minutes=5)
    after = data(
        tournament, teams=[team], starts_at=at(tournament, 10, 6), ends_at=at(tournament, 10, 20)
    )
    assert save_team_event(tournament, after).pk  # the old fixed 12 minutes would have warned


@pytest.mark.parametrize(("minute", "warns"), [(9, True), (11, False)])
def test_a_rescue_run_without_a_round_or_map_holds_ten_minutes(
    tournament, rescue_world, minute, warns
):
    from rescue.tests.factories import RescueRunFactory

    RescueRunFactory(
        stage=rescue_world["stage"],
        team=rescue_world["team"],
        field=rescue_world["field"],
        round=None,
        map=None,
        start_time=at(tournament, 10),
    )
    inside = data(
        tournament,
        teams=[rescue_world["team"]],
        starts_at=at(tournament, 10, minute),
        ends_at=at(tournament, 10, minute + 9),
    )
    if not warns:
        save_team_event(tournament, inside)
        return
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, inside)
    assert "team_run" in _kinds(error)


# --- any number of any kind of team from any league ---------------------------------------


@pytest.fixture
def mixed_audience(tournament, league, rescue_world, stage):
    """A soccer league, a Rescue league, and a third soccer league, with teams in each."""
    other = LeagueFactory(tournament=tournament, abbrev="EV", name="Evolution")
    soccer_teams = [TeamFactory(league=league, name=f"Soccer {i}") for i in range(3)]
    other_team = TeamFactory(league=other, name="Other soccer")
    return {
        "soccer": soccer_teams,
        "other": other_team,
        "rescue": rescue_world["team"],
        "rescue_league": rescue_world["league"],
        "league": league,
        "other_league": other,
    }


def test_an_event_takes_teams_of_several_leagues_and_both_sports(tournament, mixed_audience):
    world = mixed_audience
    event = save_team_event(
        tournament,
        data(
            tournament,
            leagues=[world["rescue_league"]],
            teams=[world["soccer"][0], world["other"]],
        ),
    )
    assert audience_team_ids(event) == {
        world["rescue"].pk,
        world["soccer"][0].pk,
        world["other"].pk,
    }
    assert event_league_ids(event) == {
        world["rescue_league"].pk,
        world["soccer"][0].league_id,
        world["other"].league_id,
    }
    spans = team_event_intervals(tournament)
    assert set(spans) == audience_team_ids(event)


def test_a_mixed_event_takes_any_count_including_a_whole_soccer_and_rescue_league(
    tournament, mixed_audience
):
    world = mixed_audience
    event = save_team_event(
        tournament,
        data(tournament, leagues=[world["league"], world["rescue_league"], world["other_league"]]),
    )
    assert audience_team_ids(event) == {
        *(t.pk for t in world["soccer"]),
        world["other"].pk,
        world["rescue"].pk,
    }
    single = save_team_event(
        tournament,
        data(
            tournament,
            name="Solo",
            teams=[world["rescue"]],
            starts_at=at(tournament, 12),
            ends_at=at(tournament, 12, 15),
        ),
    )
    assert audience_team_ids(single) == {world["rescue"].pk}


def test_a_mixed_event_warns_about_a_game_and_a_run_of_its_teams(
    tournament, mixed_audience, rescue_world, stage
):
    from soccer.models import Match

    world = mixed_audience
    MatchFactory(
        stage=stage,
        home_team=world["soccer"][1],
        away_team=world["soccer"][2],
        scheduled_start=at(tournament, 10, 5),
        status=Match.Status.SCHEDULED,
    )
    _run(tournament, rescue_world, slot_minutes=15, start_minute=0)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament,
            data(tournament, leagues=[world["rescue_league"]], teams=[world["soccer"][1]]),
        )
    assert {"team_game", "team_run"} <= set(_kinds(error))


def test_a_mixed_series_gives_every_team_its_own_slot(tournament, mixed_audience):
    world = mixed_audience
    teams = [world["rescue"], world["soccer"][0], world["other"]]
    created = create_series(
        tournament,
        teams,
        name="Interview",
        kind="interview",
        start=at(tournament, 9),
        slot_minutes=10,
    )
    assert len(created) == 3
    assert {tuple(event.teams.all()) for event in created} == {(t,) for t in teams}
    assert {e.starts_at for e in created} == {at(tournament, 9, m) for m in (0, 10, 20)}


# --- the people running an event are checked for clashes too ------------------------------


def _assigned(match, referee):
    from soccer.tests.factories import MatchRefereeFactory

    return MatchRefereeFactory(match=match, referee=referee)


def test_a_referee_running_an_event_is_warned_about_their_own_assignment(
    tournament, league, stage, team
):
    from soccer.models import Match

    referee = RefereeFactory(
        tournament=tournament, person__first_name="Rita", person__last_name="Ref"
    )
    match = MatchFactory(
        stage=stage,
        scheduled_start=at(tournament, 10, 5),
        status=Match.Status.SCHEDULED,
    )
    _assigned(match, referee)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, teams=[team], staff_referees=[referee]))
    assert "staff_refereeing" in _kinds(error)
    assert any("Rita Ref referees" in w.text for w in error.value.warnings)
    saved = save_team_event(
        tournament, data(tournament, teams=[team], staff_referees=[referee]), confirm=True
    )
    assert LogEntry.objects.filter(
        object_pk=str(saved.pk),
        content_type__model="teamevent",
        changes__has_key="confirmed_overlap",
    ).exists()


def test_an_account_running_an_event_counts_as_its_linked_referee(tournament, league, stage, team):
    from core.tests.factories import UserFactory
    from soccer.models import Match

    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    match = MatchFactory(
        stage=stage, scheduled_start=at(tournament, 10, 5), status=Match.Status.SCHEDULED
    )
    _assigned(match, referee)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, teams=[team], staff_users=[user]))
    assert "staff_refereeing" in _kinds(error)


def test_a_staff_member_who_is_a_team_contact_is_warned_about_that_teams_game(
    tournament, league, stage, team
):
    from core.tests.factories import UserFactory
    from soccer.models import Match

    user = UserFactory(email="coach@example.test")
    own = TeamFactory(league=league, name="Coach's team")
    own.contacts.create(email="Coach@Example.test", kind="mentor")
    MatchFactory(
        stage=stage,
        home_team=own,
        away_team=TeamFactory(league=league),
        scheduled_start=at(tournament, 10, 5),
        status=Match.Status.SCHEDULED,
    )
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, teams=[team], staff_users=[user]))
    assert "staff_game" in _kinds(error)


def test_a_person_running_two_overlapping_events_is_warned(tournament, league, team):
    referee = RefereeFactory(tournament=tournament)
    first = make(tournament, teams=[team], name="Interview A")
    first.staff_referees.set([referee])
    other = TeamFactory(league=league, name="Beta")
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, teams=[other], staff_referees=[referee]))
    assert "staff_event" in _kinds(error)


def test_staff_clashes_are_checked_in_a_series_and_cancelled_events_are_silent(
    tournament, league, stage, team
):
    from soccer.models import Match

    referee = RefereeFactory(tournament=tournament)
    match = MatchFactory(
        stage=stage, scheduled_start=at(tournament, 9, 5), status=Match.Status.SCHEDULED
    )
    _assigned(match, referee)
    plan = plan_series(
        tournament, [team], start=at(tournament, 9), slot_minutes=15, staff_referees=[referee]
    )
    assert any(w.kind == "staff_refereeing" for w in plan.flat_warnings)
    with pytest.raises(TeamEventNeedsConfirmation):
        create_series(
            tournament,
            [team],
            name="Interview",
            kind="interview",
            start=at(tournament, 9),
            slot_minutes=15,
            staff_referees=[referee],
        )
    cancelled = data(tournament, teams=[team], staff_referees=[referee], status="cancelled")
    assert save_team_event(tournament, cancelled).status == "cancelled"


def test_an_event_can_hold_several_tables_and_each_is_busy_but_it_warns(tournament, team):
    t6, t7 = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    with pytest.raises(TeamEventNeedsConfirmation) as asked:
        save_team_event(tournament, data(tournament, fields=[t6, t7], new_room=""))
    assert any("rarely span fields" in w.text for w in asked.value.warnings)
    saved = save_team_event(
        tournament, data(tournament, fields=[t6, t7], new_room=""), confirm=True
    )
    assert saved.field_ids == {t6.pk, t7.pk}
    spans = field_event_spans(tournament)
    assert set(spans) == {t6.pk, t7.pk}
    assert saved.place_label == ", ".join(sorted([t6.name, t7.name]))


def test_a_second_event_on_one_of_the_tables_is_warned(tournament, team):
    t6, t7 = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    make(tournament, name="Challenge", teams=[team], field=t6)
    with pytest.raises(TeamEventNeedsConfirmation) as asked:
        save_team_event(tournament, data(tournament, fields=[t6, t7], new_room=""))
    assert any(w.kind == "field_event" and t6.name in w.text for w in asked.value.warnings)
