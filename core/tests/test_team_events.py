"""Team events: model rules, busy time, warnings, writers and the series generator (#435)."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.db import IntegrityError, transaction

from core.archive import TournamentArchived
from core.fields.locations import room
from core.models import TeamEvent
from core.numbering import natural_name_key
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
        "fields": [room(tournament, "Room B")],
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


def slot(tournament, hour, minute=0, length=15):
    """Start and end of an event of ``length`` minutes, for ``data`` / ``make``."""
    start = at(tournament, hour, minute)
    return {"starts_at": start, "ends_at": start + datetime.timedelta(minutes=length)}


def _kinds(error):
    return [w.kind for w in error.value.warnings]


# --- the model and busy time -----------------------------------------------------------


def test_model_rules_audience_and_busy_time(tournament, league, team):
    for kwargs in ({"ends_at": datetime.datetime(2020, 1, 1, tzinfo=UTC)}, {"status": "bogus"}):
        with pytest.raises(IntegrityError), transaction.atomic():
            make(tournament, **kwargs)

    # Cancelled events leave busy time; drafts still block.
    draft = make(tournament, teams=[team], room="")
    spans = team_event_intervals(tournament, [team.pk])
    assert spans == {team.pk: [(draft.starts_at, draft.ends_at)]}
    set_cancelled(tournament, draft, cancelled=True)
    assert team_event_intervals(tournament, [team.pk]) == {}
    set_cancelled(tournament, draft, cancelled=False)
    assert team_event_intervals(tournament, [team.pk])

    # Window and team filters.
    other = TeamFactory(league=league)
    assert team_event_intervals(tournament, [other.pk]) == {}
    assert team_event_intervals(tournament, [team.pk], start=at(tournament, 11)) == {}
    assert team_event_intervals(tournament, [team.pk], end=at(tournament, 10)) == {}
    assert team_event_intervals(tournament, [team.pk], start=at(tournament, 10, 14))
    assert set(team_event_intervals(tournament)) == {team.pk}

    # Field intervals only for events that hold a location.
    table = FieldFactory(tournament=tournament)
    held = make(tournament, teams=[team], field=table, **slot(tournament, 11))
    make(tournament, teams=[team], name="Nowhere yet", room="", **slot(tournament, 12, length=60))
    assert field_event_intervals(tournament) == {table.pk: [(held.starts_at, held.ends_at)]}
    assert field_event_intervals(tournament, [table.pk + 1]) == {}

    # events_overlapping lists the events of those teams.
    mine = make(tournament, leagues=[league], **slot(tournament, 14))
    make(
        tournament,
        teams=[TeamFactory(league=LeagueFactory(tournament=tournament))],
        **slot(tournament, 14),
    )
    window = (at(tournament, 14, 5), at(tournament, 14, 6))
    assert events_overlapping(tournament, [team.pk], *window) == [mine]
    assert not events_overlapping(tournament, [team.pk], *window, exclude_pk=mine.pk)

    # The audience is teams plus league teams as of now.
    other_league = LeagueFactory(tournament=tournament)
    single = TeamFactory(league=other_league)
    event = make(tournament, teams=[single], leagues=[league], **slot(tournament, 16))
    assert audience_team_ids(event) == {team.pk, other.pk, single.pk}
    late = TeamFactory(league=league)
    assert audience_team_ids(event) == {team.pk, other.pk, single.pk, late.pk}
    team.delete()
    assert audience_team_ids(event) == {other.pk, single.pk, late.pk}
    assert event_league_ids(event) == {league.pk, other_league.pk}


# --- the writers -----------------------------------------------------------------------


def test_save_creates_audits_and_refuses_bad_input(tournament, league, team):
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
    assert TeamEvent.objects.count() == 1


def test_save_warns_about_games_runs_events_tables_and_dates_then_confirms(
    tournament, league, stage, team
):
    from soccer.models import Match

    # A game, and another event, of the team: warned, then confirmed (and the confirm is logged).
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

    # An event is not warned against itself, and cancelled ones are silent.
    own = make(tournament, teams=[team], **slot(tournament, 12))
    save_team_event(tournament, data(tournament, teams=[team], **slot(tournament, 12)), event=own)
    gone = make(tournament, teams=[team], name="Gone", status="cancelled", **slot(tournament, 12))
    assert gone.status == "cancelled"
    moved = data(tournament, teams=[team], name="Moved", **slot(tournament, 12))
    save_team_event(tournament, moved, event=own)

    # A table with a game at the time is a warning.
    table = FieldFactory(tournament=tournament)
    MatchFactory(stage=stage, field=table, scheduled_start=at(tournament, 14, 5))
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, data(tournament, fields=[table], **slot(tournament, 14)))
    assert any(w.kind == "field_game" for w in error.value.warnings)

    # Outside the tournament dates is a warning.
    far = datetime.timedelta(days=40)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament,
            data(tournament, starts_at=at(tournament, 10) - far, ends_at=at(tournament, 11) - far),
        )
    assert error.value.warnings[0].kind == "outside_dates"

    # An event can hold several tables: each is busy, but it warns.
    t6, t7 = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    several = data(tournament, fields=[t6, t7], **slot(tournament, 15))
    with pytest.raises(TeamEventNeedsConfirmation) as asked:
        save_team_event(tournament, several)
    assert any("more than one location" in w.text for w in asked.value.warnings)
    saved = save_team_event(tournament, several, confirm=True)
    assert saved.field_ids == {t6.pk, t7.pk}
    assert set(field_event_spans(tournament)) >= {t6.pk, t7.pk}
    # Natural order, as held_fields sorts: "Field 99" before "Field 100".
    assert saved.place_label == ", ".join(sorted([t6.name, t7.name], key=natural_name_key))

    # A second event on one of the tables is warned.
    t8, t9 = FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)
    make(tournament, name="Challenge", teams=[team], field=t8, **slot(tournament, 16))
    with pytest.raises(TeamEventNeedsConfirmation) as asked:
        save_team_event(tournament, data(tournament, fields=[t8, t9], **slot(tournament, 16)))
    assert any(w.kind == "field_event" and t8.name in w.text for w in asked.value.warnings)


@pytest.mark.sweep
def test_publish_without_a_place_then_an_archived_tournament_refuses_every_writer(tournament, team):
    good = make(tournament, teams=[team])
    nobody = make(tournament, name="Nowhere", room="")
    publish_events(tournament, [good, nobody])
    good.refresh_from_db()
    nobody.refresh_from_db()
    assert good.publish_state == "published" and good.place_label == "Room B"
    assert nobody.publish_state == "published"

    event = make(tournament, teams=[team], name="Later", **slot(tournament, 12))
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
    assert event.status == "scheduled" and TeamEvent.objects.count() == 3


# --- the series generator --------------------------------------------------------------


def test_series_refuses_bad_input_gives_every_team_a_slot_and_warns_on_a_busy_team(
    tournament, league, team
):
    args = {"name": "x", "kind": "interview", "start": at(tournament, 9), "slot_minutes": 15}
    with pytest.raises(TeamEventError):
        create_series(tournament, [], **args)
    foreign = TeamFactory(league=LeagueFactory(tournament=TournamentFactory()))
    with pytest.raises(TeamEventError):
        create_series(tournament, [foreign], **args)
    with pytest.raises(TeamEventError):
        plan_series(tournament, [foreign], start=at(tournament, 9), slot_minutes=0)

    teams = [TeamFactory(league=league, name=f"Team {i:02d}") for i in range(5)]
    created = create_series(
        tournament,
        teams,
        name="Interview",
        kind="interview",
        start=at(tournament, 10),
        slot_minutes=15,
    )
    assert len(created) == 5
    assert len({e.series for e in created}) == 1 and created[0].series
    assert [e.starts_at for e in created] == [
        at(tournament, 10) + datetime.timedelta(minutes=15 * i) for i in range(5)
    ]
    assert all(
        e.is_draft and e.ends_at - e.starts_at == datetime.timedelta(minutes=15) for e in created
    )
    assert created[3].name == "Interview: Team 03"
    assert list(created[3].teams.all()) == [teams[3]]
    creates = LogEntry.objects.filter(
        content_type__model="teamevent", action=LogEntry.Action.CREATE
    )
    assert creates.count() == 5

    # A busy team warns and nothing is created until confirmed.
    other = TeamFactory(league=league)
    make(tournament, teams=[other], **slot(tournament, 14, 15))
    args = {
        "name": "Interview",
        "kind": "interview",
        "start": at(tournament, 14),
        "slot_minutes": 15,
    }
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        create_series(tournament, [team, other], **args)
    assert len(error.value.warnings) == 1
    assert TeamEvent.objects.count() == 6
    created = create_series(tournament, [team, other], confirm=True, **args)
    assert len(created) == 2
    flagged = LogEntry.objects.filter(
        content_type__model="teamevent", changes__has_key="confirmed_overlap"
    )
    assert flagged.count() == 1


def test_series_gap_dst_and_far_time_zones_keep_real_minutes():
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

    tournament = TournamentFactory(timezone="Asia/Kolkata")
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    (event,) = create_series(
        tournament,
        [team],
        name="Interview",
        kind="interview",
        start=at(tournament, 9, 30),
        slot_minutes=15,
    )
    assert event.starts_at == datetime.datetime.combine(
        tournament.start_date, datetime.time(4), tzinfo=UTC
    )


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

    round_ = world["round_factory"](stage=world["stage"], slot_minutes=slot_minutes)
    return RescueRunFactory(
        stage=world["stage"],
        team=world["team"],
        field=world["field"],
        round=round_,
        map=None,
        start_time=at(tournament, start_hour, start_minute),
    )


@pytest.mark.sweep
def test_a_rescue_run_holds_its_rounds_slot_length(tournament, rescue_world):
    from rescue.tests.factories import RescueRunFactory

    team = rescue_world["team"]

    def probe(hour, minute, length):
        return data(tournament, teams=[team], **slot(tournament, hour, minute, length))

    _run(tournament, rescue_world, slot_minutes=30)
    # 10:20 is past the old fixed 12 minutes but inside this round's 30-minute slot.
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, probe(10, 20, 15))
    assert "team_run" in _kinds(error)
    assert save_team_event(tournament, probe(10, 30, 15)).pk

    # A short slot does not warn after it ends (the old fixed 12 minutes would have).
    _run(tournament, rescue_world, slot_minutes=5, start_hour=12)
    assert save_team_event(tournament, probe(12, 6, 14)).pk

    # A run without a round or map holds ten minutes.
    RescueRunFactory(
        stage=rescue_world["stage"],
        team=team,
        field=rescue_world["field"],
        round=None,
        map=None,
        start_time=at(tournament, 14),
    )
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, probe(14, 9, 9))
    assert "team_run" in _kinds(error)
    assert save_team_event(tournament, probe(14, 11, 9)).pk


# --- any number of any kind of team from any league ---------------------------------------


@pytest.mark.sweep
def test_an_event_takes_any_count_of_teams_from_any_league_and_sport(
    tournament, league, rescue_world, stage
):
    from soccer.models import Match

    other_league = LeagueFactory(tournament=tournament, abbrev="EV", name="Evolution")
    soccer = [TeamFactory(league=league, name=f"Soccer {i}") for i in range(3)]
    other = TeamFactory(league=other_league, name="Other soccer")
    rescue, rescue_league = rescue_world["team"], rescue_world["league"]

    # Teams of several leagues and both sports.
    event = save_team_event(
        tournament,
        data(tournament, leagues=[rescue_league], teams=[soccer[0], other], **slot(tournament, 8)),
    )
    assert audience_team_ids(event) == {rescue.pk, soccer[0].pk, other.pk}
    assert event_league_ids(event) == {rescue_league.pk, league.pk, other_league.pk}
    assert set(team_event_intervals(tournament)) == audience_team_ids(event)

    # A whole soccer and Rescue league, and a single team.
    event = save_team_event(
        tournament,
        data(tournament, leagues=[league, rescue_league, other_league], **slot(tournament, 10)),
    )
    assert audience_team_ids(event) == {*(t.pk for t in soccer), other.pk, rescue.pk}
    single = save_team_event(
        tournament, data(tournament, name="Solo", teams=[rescue], **slot(tournament, 12))
    )
    assert audience_team_ids(single) == {rescue.pk}

    # A mixed series gives every team its own slot.
    teams = [rescue, soccer[0], other]
    created = create_series(
        tournament,
        teams,
        name="Interview",
        kind="interview",
        start=at(tournament, 9),
        slot_minutes=10,
    )
    assert len(created) == 3
    assert {tuple(e.teams.all()) for e in created} == {(t,) for t in teams}
    assert {e.starts_at for e in created} == {at(tournament, 9, m) for m in (0, 10, 20)}

    # A mixed event warns about a game and a run of its teams.
    MatchFactory(
        stage=stage,
        home_team=soccer[1],
        away_team=soccer[2],
        scheduled_start=at(tournament, 14, 5),
        status=Match.Status.SCHEDULED,
    )
    _run(tournament, rescue_world, slot_minutes=15, start_hour=14)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament,
            data(tournament, leagues=[rescue_league], teams=[soccer[1]], **slot(tournament, 14)),
        )
    assert {"team_game", "team_run"} <= set(_kinds(error))


# --- the people running an event are checked for clashes too ------------------------------


def _assigned(match, referee):
    from soccer.tests.factories import MatchRefereeFactory

    return MatchRefereeFactory(match=match, referee=referee)


def test_the_people_running_an_event_are_checked_for_clashes(tournament, league, stage, team):
    from core.tests.factories import UserFactory
    from soccer.models import Match

    def game(hour, minute=5, **fields):
        return MatchFactory(
            stage=stage,
            scheduled_start=at(tournament, hour, minute),
            status=Match.Status.SCHEDULED,
            **fields,
        )

    # A referee running an event is warned about their own assignment, then confirms.
    referee = RefereeFactory(
        tournament=tournament, person__first_name="Rita", person__last_name="Ref"
    )
    _assigned(game(10), referee)
    probe = data(tournament, teams=[team], staff_referees=[referee], **slot(tournament, 10))
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(tournament, probe)
    assert "staff_refereeing" in _kinds(error)
    assert any("Rita Ref referees" in w.text for w in error.value.warnings)
    saved = save_team_event(tournament, probe, confirm=True)
    assert LogEntry.objects.filter(
        object_pk=str(saved.pk),
        content_type__model="teamevent",
        changes__has_key="confirmed_overlap",
    ).exists()

    # An account running an event counts as its linked referee.
    user = UserFactory()
    linked = RefereeFactory(tournament=tournament, person__user=user)
    _assigned(game(11), linked)
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament, data(tournament, teams=[team], staff_users=[user], **slot(tournament, 11))
        )
    assert "staff_refereeing" in _kinds(error)

    # A staff member who is a team contact is warned about that team's game.
    coach = UserFactory(email="coach@example.test")
    own = TeamFactory(league=league, name="Coach's team")
    own.contacts.create(email="Coach@Example.test", kind="mentor")
    game(12, home_team=own, away_team=TeamFactory(league=league))
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament, data(tournament, teams=[team], staff_users=[coach], **slot(tournament, 12))
        )
    assert "staff_game" in _kinds(error)

    # A person running two overlapping events is warned.
    runner = RefereeFactory(tournament=tournament)
    make(tournament, teams=[team], name="Interview A", **slot(tournament, 13)).staff_referees.set(
        [runner]
    )
    beta = TeamFactory(league=league, name="Beta")
    with pytest.raises(TeamEventNeedsConfirmation) as error:
        save_team_event(
            tournament,
            data(tournament, teams=[beta], staff_referees=[runner], **slot(tournament, 13)),
        )
    assert "staff_event" in _kinds(error)

    # Staff clashes are checked in a series, and cancelled events are silent.
    busy = RefereeFactory(tournament=tournament)
    _assigned(game(9), busy)
    plan = plan_series(
        tournament, [team], start=at(tournament, 9), slot_minutes=15, staff_referees=[busy]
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
            staff_referees=[busy],
        )
    cancelled = data(
        tournament, teams=[team], staff_referees=[busy], status="cancelled", **slot(tournament, 9)
    )
    assert save_team_event(tournament, cancelled).status == "cancelled"


def test_the_warning_list_drops_repeats_and_cuts_off_with_a_count():
    from core.team_events.overlaps import summarise
    from core.team_events.service import EventWarning

    warnings = [EventWarning("team", f"Clash {n}") for n in (1, 1, 2, 3, 4)]
    assert summarise(warnings, limit=2) == ["Clash 1", "Clash 2", "... and 2 more"]
