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
from core.team_events.service import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    audiences,
    event_league_ids,
    event_spans,
    events_overlapping,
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
    assert event_spans(tournament, "team", start=at(tournament, 11)) == {}
    assert event_spans(tournament, "team", end=at(tournament, 10)) == {}
    assert set(event_spans(tournament, "team", start=at(tournament, 10, 14))) == {team.pk}

    # Field spans only for events that hold a location.
    table = FieldFactory(tournament=tournament)
    held = make(tournament, teams=[team], field=table, **slot(tournament, 11))
    make(tournament, teams=[team], name="Nowhere yet", room="", **slot(tournament, 12, length=60))
    assert event_spans(tournament, "field") == {
        table.pk: [(held.starts_at, held.ends_at, held.name)]
    }

    # events_overlapping lists the events of those teams.
    mine = make(tournament, leagues=[league], **slot(tournament, 14))
    make(
        tournament,
        teams=[TeamFactory(league=LeagueFactory(tournament=tournament))],
        **slot(tournament, 14),
    )
    window = (at(tournament, 14, 5), at(tournament, 14, 6))
    assert events_overlapping(tournament, [team.pk], *window) == [mine]

    # The audience is teams plus league teams as of now.
    other_league = LeagueFactory(tournament=tournament)
    single = TeamFactory(league=other_league)
    event = make(tournament, teams=[single], leagues=[league], **slot(tournament, 16))
    assert audiences([event])[event.pk] == {team.pk, other.pk, single.pk}
    late = TeamFactory(league=league)
    assert audiences([event])[event.pk] == {team.pk, other.pk, single.pk, late.pk}
    team.delete()
    assert audiences([event])[event.pk] == {other.pk, single.pk, late.pk}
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
    assert set(event_spans(tournament, "field")) >= {t6.pk, t7.pk}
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
    event.refresh_from_db()
    assert event.status == "scheduled" and TeamEvent.objects.count() == 3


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
    assert audiences([event])[event.pk] == {rescue.pk, soccer[0].pk, other.pk}
    assert event_league_ids(event) == {rescue_league.pk, league.pk, other_league.pk}
    assert set(event_spans(tournament, "team")) == audiences([event])[event.pk]

    # A whole soccer and Rescue league, and a single team.
    event = save_team_event(
        tournament,
        data(tournament, leagues=[league, rescue_league, other_league], **slot(tournament, 10)),
    )
    assert audiences([event])[event.pk] == {*(t.pk for t in soccer), other.pk, rescue.pk}
    single = save_team_event(
        tournament, data(tournament, name="Solo", teams=[rescue], **slot(tournament, 12))
    )
    assert audiences([single])[single.pk] == {rescue.pk}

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

    # A cancelled event is silent.
    busy = RefereeFactory(tournament=tournament)
    _assigned(game(9), busy)
    cancelled = data(
        tournament, teams=[team], staff_referees=[busy], status="cancelled", **slot(tournament, 9)
    )
    assert save_team_event(tournament, cancelled).status == "cancelled"


def test_the_warning_list_drops_repeats_and_cuts_off_with_a_count():
    from core.team_events.overlaps import summarise
    from core.team_events.service import EventWarning

    warnings = [EventWarning("team", f"Clash {n}") for n in (1, 1, 2, 3, 4)]
    assert summarise(warnings, limit=2) == ["Clash 1", "Clash 2", "... and 2 more"]
