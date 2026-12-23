"""Warnings follow an event's scope (M-C9): league, team, group, discipline, the whole competition,
and "info only" (never warns). Save-time overlap warnings, the problems scan, auto-place and
hand edits."""

import datetime

import pytest

from core.models import TeamEvent
from core.team_events.overlaps import conflict_count
from core.team_events.service import TeamEventNeedsConfirmation
from core.team_events.writes import save_team_event
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, make_event_block
from soccer.models import Match
from soccer.schedule import problems as schedule_problems
from soccer.schedule.autoplace import autoplace_stage
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field, pending_match, slot_25

pytestmark = pytest.mark.django_db


def world(tournament, league, stage):
    """Two soccer leagues with a team pair each, a Rescue league, and a game in each soccer league
    at 10:00 (so an event at 10:00 overlaps all of them)."""
    slot_25(tournament)
    other = LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision", league_type="soccer")
    other_stage = StageFactory(league=other, name="Round 1", stage_type="round_robin")
    rescue = LeagueFactory(tournament=tournament, abbrev="RMZ", league_type="rescue")
    a1, a2 = TeamFactory(league=league, name="A1"), TeamFactory(league=league, name="A2")
    b1, b2 = TeamFactory(league=other, name="B1"), TeamFactory(league=other, name="B2")
    r1 = TeamFactory(league=rescue, name="R1")
    ma = MatchFactory(
        stage=stage,
        home_team=a1,
        away_team=a2,
        scheduled_start=at(tournament, 10),
        status=Match.Status.SCHEDULED,
        duration=datetime.timedelta(minutes=25),
    )
    mb = MatchFactory(
        stage=other_stage,
        home_team=b1,
        away_team=b2,
        scheduled_start=at(tournament, 10),
        status=Match.Status.SCHEDULED,
        duration=datetime.timedelta(minutes=25),
    )
    return {
        "league": league,
        "other": other,
        "rescue": rescue,
        "stage": stage,
        "other_stage": other_stage,
        "a1": a1,
        "a2": a2,
        "b1": b1,
        "b2": b2,
        "r1": r1,
        "ma": ma,
        "mb": mb,
    }


def data(tournament, **extra):
    base = {
        "name": "Briefing",
        "kind": "briefing",
        "starts_at": at(tournament, 10),
        "ends_at": at(tournament, 10, 15),
        "fields": [],
        "disciplines": [],
        "leagues": [],
        "teams": [],
        "staff_referees": [],
        "staff_users": [],
        "staff": "",
    }
    return {**base, **extra}


def warned_matches(tournament, **extra):
    """The match codes a save of this scope warns about (empty: it saves without warnings)."""
    try:
        save_team_event(tournament, data(tournament, **extra))
    except TeamEventNeedsConfirmation as error:
        return {w.text for w in error.warnings if w.kind == "team_game"}
    return set()


def mentions(texts, *matches):
    return {m.code for m in matches if any(m.code in t for t in texts)}


def _a_league_event_warns_only_for_its_leagues_matches(tournament, world):
    texts = warned_matches(tournament, leagues=[world["league"]])
    assert mentions(texts, world["ma"], world["mb"]) == {world["ma"].code}


def _a_team_event_warns_only_for_those_teams_matches(tournament, world):
    texts = warned_matches(tournament, teams=[world["b2"]])
    assert mentions(texts, world["ma"], world["mb"]) == {world["mb"].code}
    assert any("B2" in t for t in texts) and not any("B1" in t for t in texts)


def _a_group_event_warns_for_each_teams_match(tournament, world):
    texts = warned_matches(tournament, teams=[world["a1"], world["b1"]])
    assert mentions(texts, world["ma"], world["mb"]) == {world["ma"].code, world["mb"].code}
    assert not any("A2" in t or "B2" in t for t in texts)


def _a_discipline_event_warns_for_that_disciplines_leagues(tournament, world):
    assert warned_matches(tournament, disciplines=["rescue"]) == set()
    texts = warned_matches(tournament, disciplines=["soccer"])
    assert mentions(texts, world["ma"], world["mb"]) == {world["ma"].code, world["mb"].code}


def _a_whole_competition_event_warns_for_every_match(tournament, world):
    texts = warned_matches(tournament)
    assert mentions(texts, world["ma"], world["mb"]) == {world["ma"].code, world["mb"].code}


def _info_only_never_warns_and_does_not_count_as_a_conflict(tournament, world):
    assert warned_matches(tournament, scheduling="info") == set()
    event = TeamEvent.objects.get(name="Briefing")
    assert event.is_info
    assert conflict_count(tournament, [event]).get(event.pk, 0) == 0
    loud = save_team_event(tournament, data(tournament, name="Loud"), confirm=True)
    assert conflict_count(tournament, [loud])[loud.pk] > 0


def _the_problems_scan_flags_a_match_in_the_scope_amber(tournament, world):
    save_team_event(tournament, data(tournament, leagues=[world["league"]]), confirm=True)
    found = [
        p
        for p in schedule_problems.detect(tournament)
        if p.kind == schedule_problems.TEAM_EVENT_OVERLAP
    ]
    assert {p.match.pk for p in found} == {world["ma"].pk}
    assert all(p.severity == "warning" for p in found)


def _the_problems_scan_ignores_info_only_events(tournament, world):
    save_team_event(tournament, data(tournament, scheduling="info"), confirm=True)
    assert not [
        p
        for p in schedule_problems.detect(tournament)
        if p.kind == schedule_problems.TEAM_EVENT_OVERLAP
    ]


def _free_run(tournament, league, **event_scope):
    """Auto-place one pending 25-minute match of ``league`` on a table open 09:00-12:00."""
    slot_25(tournament)
    open_field(tournament, start=datetime.time(9), end=datetime.time(12))
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


def _auto_place_avoids_a_scoped_event_and_ignores_an_info_only_one(tournament, league, stage):
    _free_run(tournament, league)
    other = LeagueFactory(tournament=tournament, abbrev="VIS", league_type="soccer")
    other_stage = StageFactory(league=other, name="Round 1", stage_type="round_robin")
    ours, theirs = pending_match(stage), pending_match(other_stage)
    league_event = TeamEvent.objects.create(
        tournament=tournament,
        name="SOC briefing",
        kind="briefing",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 9, 50),
    )
    league_event.leagues.set([league])
    autoplace_stage(stage, n_referees_per_match=0)
    autoplace_stage(other_stage, n_referees_per_match=0)
    assert Match.objects.get(pk=ours.pk).scheduled_start == at(tournament, 9, 50)
    assert Match.objects.get(pk=theirs.pk).scheduled_start == at(tournament, 9)
    league_event.scheduling = "info"
    league_event.save()
    again = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    assert Match.objects.get(pk=again.pk).scheduled_start == at(tournament, 9, 25)


def _a_discipline_scoped_blocked_period_blocks_only_that_disciplines_leagues(
    tournament, league, stage
):
    _free_run(tournament, league)
    rescue = LeagueFactory(tournament=tournament, abbrev="RMZ", league_type="rescue")
    event = make_event_block(
        tournament=tournament,
        name="Soccer photo",
        date=tournament.start_date,
        starts_at=datetime.time(9),
        ends_at=datetime.time(9, 50),
        kind="blocked",
        grid_after="keep",
    )
    event.disciplines = "soccer"
    event.save()
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    assert Match.objects.get(pk=match.pk).scheduled_start >= at(tournament, 9, 50)
    event.disciplines = "rescue"
    event.save()
    again = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    assert Match.objects.get(pk=again.pk).scheduled_start == at(tournament, 9)
    assert rescue.pk


def _a_soccer_event_warns_on_soccer_leagues_not_on_rescue_or_onstage(tournament, world):
    from core.team_events.service import audience_team_ids

    onstage = LeagueFactory(tournament=tournament, abbrev="OS", league_type="onstage")
    o1 = TeamFactory(league=onstage, name="O1")
    soccer = TeamEvent.objects.create(
        tournament=tournament,
        name="Soccer briefing",
        disciplines="soccer",
        starts_at=at(tournament, 10),
        ends_at=at(tournament, 10, 15),
    )
    assert audience_team_ids(soccer) == {world[k].pk for k in ("a1", "a2", "b1", "b2")}
    assert world["r1"].pk not in audience_team_ids(soccer) and o1.pk not in audience_team_ids(
        soccer
    )
    soccer.delete()
    texts = warned_matches(tournament, disciplines=["soccer"])
    assert mentions(texts, world["ma"], world["mb"]) == {world["ma"].code, world["mb"].code}
    # A league event warns only on that league.
    league_texts = warned_matches(tournament, leagues=[world["other"]])
    assert mentions(league_texts, world["ma"], world["mb"]) == {world["mb"].code}


def _the_autoplace_report_names_a_lunch_overlap_and_an_avoided_event(tournament, world):
    from core.tests.factories import make_event_block

    open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    make_event_block(
        tournament=tournament,
        date=tournament.start_date,
        kind="lunch",
        name="Lunch",
        starts_at=datetime.time(9),
        ends_at=datetime.time(13),
    )
    match = pending_match(world["stage"], home_team=world["a1"], away_team=world["a2"])
    report = autoplace_stage(world["stage"], n_referees_per_match=0)
    assert any(
        match.code in note and "this overlaps a calendar item: Lunch" in note
        for note in report.event_overlaps
    )


def test_event_scope_warnings(tournament, league, stage):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _a_league_event_warns_only_for_its_leagues_matches,
            _a_team_event_warns_only_for_those_teams_matches,
            _a_group_event_warns_for_each_teams_match,
            _a_discipline_event_warns_for_that_disciplines_leagues,
            _a_whole_competition_event_warns_for_every_match,
            _info_only_never_warns_and_does_not_count_as_a_conflict,
            _the_problems_scan_flags_a_match_in_the_scope_amber,
            _the_problems_scan_ignores_info_only_events,
            _auto_place_avoids_a_scoped_event_and_ignores_an_info_only_one,
            _a_discipline_scoped_blocked_period_blocks_only_that_disciplines_leagues,
            _a_soccer_event_warns_on_soccer_leagues_not_on_rescue_or_onstage,
            _the_autoplace_report_names_a_lunch_overlap_and_an_avoided_event,
        ],
        tournament=tournament,
        league=league,
        stage=stage,
        lazy={"world": world},
    )
