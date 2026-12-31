"""The to-dos that ask to fix a match, a referee or a team list, or to say that it is fine: they
name the problem, go away once it is solved, and come back after a dismissal only with a new one."""

import datetime as dt

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.management.commands.generate_regular_notifications import run_timed_work
from core.models import PersonAvailability, StageEntry, TeamEvent, TodoDismissal
from core.setup.todo import TodoContext, Urgency, lapse_solved
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer import todo
from soccer.models import ControllerUpdate, Match
from soccer.referees.assignments import assign_referee
from soccer.schedule import problems
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, change_schedule
from soccer.services.auto_seed import auto_seed_from_source
from soccer.services.stage_source import changed_qualifiers
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
    report_match,
)
from soccer.tests.live_controller import mint
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, scheduled_match

pytestmark = pytest.mark.django_db
MINUTE = dt.timedelta(minutes=1)


def _change(row, **values):
    for name, value in values.items():
        setattr(row, name, value)
    row.save()


@pytest.fixture
def found(tournament, league):
    """The league's to-dos of one step at a time of the first day (default: 08:00)."""

    def find(step, now=None):
        ctx = TodoContext.load(tournament, staff=None, now=now or at(tournament, 8))
        return [item for item in todo.items(league, ctx) if item.step == step]

    return find


@pytest.fixture
def dismiss(tournament, host):
    def _dismiss(item):
        for key in item.covers or (item.key,):
            TodoDismissal.objects.get_or_create(
                tournament=tournament, key=key, defaults={"dismissed_by": host}
            )

    return _dismiss


def test_matches_that_start_next_with_too_few_referees(tournament, stage, league, found, dismiss):
    template = tournament.schedule_template
    template.referees_per_match = 2
    template.save()
    first = scheduled_match(stage, start=at(tournament, 9))
    scheduled_match(stage, start=at(tournament, 9) + dt.timedelta(days=1))
    scheduled_match(stage, start=at(tournament, 7))  # it started: nothing to plan any more
    referee = eligible_referee(league)
    MatchRefereeFactory(match=first, referee=referee)

    (item,) = found("few_referees")
    assert item.title == f"{first.code} has 1 of 2 referees"
    assert item.urgency(at(tournament, 8)) == Urgency.NOW
    (early,) = found("few_referees", at(tournament, 1))
    assert early.urgency(at(tournament, 1)) == Urgency.TODAY
    assert found("few_referees", at(tournament, 9, 1)) == []

    dismiss(item)
    assert found("few_referees")[0].dismissed
    # One more drops out: that is worse than what was dismissed. With them back it is not.
    first.match_referees.all().delete()
    (worse,) = found("few_referees")
    assert not worse.dismissed and worse.title == f"{first.code} has no referee"
    MatchRefereeFactory(match=first, referee=referee)
    assert found("few_referees")[0].dismissed

    # The dismissal lapses once a match has enough referees: then the same gap is news again.
    second = MatchRefereeFactory(match=first, referee=eligible_referee(league))
    assert run_timed_work(tournament.pk, at(tournament, 8))
    second.delete()
    assert not found("few_referees")[0].dismissed

    # Several matches of a day are one line.
    scheduled_match(stage, start=at(tournament, 15))
    (item,) = found("few_referees")
    assert not item.dismissed and item.title == "2 matches today have too few referees"
    SoccerStageConfigFactory(stage=stage, referees_per_match=0)
    assert found("few_referees") == []


def test_only_solved_problems_lapse(tournament, stage, found, dismiss, host):
    """An unsolved one stays dismissed, and so does any other to-do."""
    semi = MatchFactory(stage=stage, status=Match.Status.CANCELLED)
    final = MatchFactory(stage=stage, home_team=None, home_placeholder=f"Winner of {semi.code}")
    dismiss(found("unfilled_match")[0])
    other = f"league:{stage.league_id}:plan"
    TodoDismissal.objects.create(tournament=tournament, key=other, dismissed_by=host)
    with CaptureQueriesContext(connection) as queries:
        assert lapse_solved(tournament, timezone.now()) == 0
    # Live scores wait for the tournament's lock.
    assert not [query for query in queries if "FOR UPDATE" in query["sql"]]
    _change(final, home_team=TeamFactory(league=stage.league))
    assert lapse_solved(tournament, timezone.now()) == 1
    assert [row.key for row in TodoDismissal.objects.all()] == [other]


def test_a_referee_in_two_matches_at_once(tournament, stage, league, found, dismiss):
    first = scheduled_match(stage, start=at(tournament, 9))
    second = scheduled_match(stage, start=at(tournament, 10))
    referee = eligible_referee(league)
    MatchRefereeFactory(match=first, referee=referee)
    MatchRefereeFactory(match=second, referee=referee)
    step = "referee_overlap"
    assert found(step) == []
    _change(second, scheduled_start=at(tournament, 9, 10))
    (item,) = found(step)
    assert item.title == f"{referee} is assigned to {first.code} and {second.code} at the same time"
    assert item.url == reverse("soccer:match_edit", args=[tournament.slug, second.number])

    dismiss(item)
    assert found(step)[0].dismissed
    third = scheduled_match(stage, start=at(tournament, 9, 20))
    MatchRefereeFactory(match=third, referee=referee)
    (item,) = found(step)
    assert not item.dismissed and item.title.startswith("3 overlapping matches share")
    # Over, or a result is in: nobody can change it any more.
    assert found(step, at(tournament, 12)) == []
    report_match(first, 1, 0)
    report_match(third, 1, 0)
    assert found(step) == []


def test_a_referee_whose_hours_no_longer_cover_a_match(tournament, stage, league, found, dismiss):
    field = open_field(tournament, end=dt.time(18))
    match = scheduled_match(stage, start=at(tournament, 9), field=field)
    referee = eligible_referee(league)  # 08:00 to 14:00
    assign_referee(match, referee)
    # Assigned outside their hours, or without any: that warned then and is no to-do.
    late = eligible_referee(league, starts_at=at(tournament, 15), ends_at=at(tournament, 16))
    assign_referee(match, late)
    assign_referee(match, RefereeFactory(tournament=tournament))
    step = "referee_hours"
    assert found(step) == []

    def move(hour, minute=0):
        match.refresh_from_db()
        change = ScheduleChange(match, match.version, at(tournament, hour, minute), field)
        change_schedule([change], confirmed_kinds=registry.CONFIRMABLE_KINDS)

    move(13, 50)
    (item,) = found(step)
    assert item.title == f"{referee} is assigned to {match.code} outside their hours"
    assert item.url == reverse("soccer:match_edit", args=[tournament.slug, match.number])
    dismiss(item)
    assert found(step)[0].dismissed
    move(14, 30)  # another move is another question
    assert not found(step)[0].dismissed
    dismiss(found(step)[0])
    move(9)
    assert found(step) == []
    assert lapse_solved(tournament, at(tournament, 8))

    # Two windows that touch cover the match; hours cut short, or taken away, do not.
    row = PersonAvailability.objects.get(person=referee.person)
    _change(row, ends_at=at(tournament, 9, 10))
    rest = PersonAvailability.objects.create(
        person=referee.person, starts_at=at(tournament, 9, 10), ends_at=at(tournament, 9, 50)
    )
    assert found(step) == []
    second = scheduled_match(stage, start=at(tournament, 9, 25), field=open_field(tournament))
    assign_referee(second, referee)
    rest.delete()
    (item,) = found(step)
    assert not item.dismissed and item.title.startswith("2 matches have a referee outside")
    assert item.url.endswith("#schedule-problems")
    listed = [p for p in problems.detect(tournament) if p.kind == step]
    assert {p.match.pk for p in listed} == {match.pk, second.pk}
    assert registry.sentence(step, referee=late) in listed[0].detail
    row.delete()
    assert len(found(step)) == 1


def test_a_calendar_item_in_the_way_of_a_match(tournament, stage, found, dismiss):
    field = open_field(tournament)
    match = scheduled_match(stage, start=at(tournament, 9), field=field)
    interview = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 9, 15),
    )
    interview.teams.set([match.home_team])
    item_of = {"tournament": tournament, "kind": "other", "ends_at": at(tournament, 10)}
    tidy = TeamEvent.objects.create(name="Tidy", starts_at=at(tournament, 9), **item_of)
    _change(tidy, scheduling="try")
    (item,) = found("calendar_overlap")
    assert item.title == f"{match.code} overlaps Interview"
    dismiss(item)
    assert found("calendar_overlap")[0].dismissed
    lunch = TeamEvent.objects.create(name="Lunch", starts_at=at(tournament, 9, 10), **item_of)
    _change(lunch, scheduling="avoid")
    (item,) = found("calendar_overlap")
    assert not item.dismissed and item.title == f"{match.code} overlaps Interview and Lunch"
    second = scheduled_match(stage, start=at(tournament, 9, 30))
    assert found("calendar_overlap")[0].title.startswith("2 matches of ")
    for moved in (match, second):
        _change(moved, scheduled_start=at(tournament, 11))
    assert found("calendar_overlap") == []


def test_a_knockout_match_whose_feeder_gave_it_no_team(tournament, stage, league, found):
    semi = MatchFactory(stage=stage)
    final = MatchFactory(stage=stage, home_team=None, home_placeholder=f"Winner of {semi.code}")
    assert found("unfilled_match") == []
    _change(semi, status=Match.Status.CANCELLED)
    (item,) = found("unfilled_match")
    assert item.title == f"{final.code} still waits for a team"
    assert f"{semi.code} (cancelled)" in item.hint
    assert item.url.endswith("#match-teams")
    _change(final, home_team=TeamFactory(league=league))
    assert found("unfilled_match") == []


@pytest.fixture
def advanced(league):
    """Three teams played a round robin, and Advance took the best two into the final."""
    source = StageFactory(league=league, name="Groups", stage_type="round_robin", order=1)
    SoccerStageConfigFactory(stage=source)
    target = StageFactory(league=league, name="Final", stage_type="single_elim", order=2)
    SoccerStageConfigFactory(stage=target, se_bracket_size=2, seed_source_stage=source)
    ada, bob, cem = (TeamFactory(league=league, name=name) for name in ("Ada", "Bob", "Cem"))
    for team in (ada, bob, cem):
        StageEntryFactory(stage=source, team=team)
    report_match(MatchFactory(stage=source, home_team=ada, away_team=bob), 3, 0)
    report_match(MatchFactory(stage=source, home_team=ada, away_team=cem), 3, 0)
    decider = report_match(MatchFactory(stage=source, home_team=bob, away_team=cem), 2, 0)

    def advance(*teams):
        auto_seed_from_source(target, selected_team_ids=[team.pk for team in teams])
        MatchFactory(stage=target, home_team=teams[0], away_team=teams[1])
        return target.league.stages.select_related("soccer_config").get(pk=target.pk)

    return advance, (ada, bob, cem), decider


def _correct(match, home, away):
    points = Match.auto_points_for(home, away, match.stage.league.scoring())
    _change(
        match,
        home_goals=home,
        away_goals=away,
        home_points=points[0],
        away_points=points[1],
        reported_at=timezone.now(),
    )


def test_a_corrected_result_that_changes_who_goes_on(advanced, found, dismiss):
    advance, (ada, bob, cem), decider = advanced
    target = advance(ada, bob)
    step = "changed_qualifiers"
    assert found(step) == []
    _correct(decider, 3, 0)  # another score, the same teams go on
    assert found(step) == []
    _correct(decider, 0, 2)
    (item,) = found(step)
    assert item.title == "Check the teams of Final: a result of Groups changed"
    assert "Cem now qualifies but is not in it; Bob is in it" in item.hint
    dismiss(item)
    assert found(step)[0].dismissed
    StageEntry.objects.get(stage=target, team=bob).delete()
    StageEntryFactory(stage=target, team=cem)
    assert found(step) == []


def test_teams_picked_by_hand_raise_nothing(advanced, django_assert_num_queries):
    advance, (ada, _bob, cem), decider = advanced
    target = advance(ada, cem)  # Bob qualified, the host took Cem
    with django_assert_num_queries(1):  # nothing is ranked
        assert changed_qualifiers([target]) == []
    _correct(decider, 4, 0)
    assert changed_qualifiers([target]) == []
    _correct(decider, 0, 4)  # now Cem qualifies, who is in it
    assert changed_qualifiers([target]) == []


@pytest.mark.parametrize(
    ("teams", "sent", "saved", "waits"),
    [
        ("planned", (2, 1), None, True),
        ("planned", (2, 1), (2, 1), False),
        ("swapped", (1, 2), (2, 1), False),  # the controller's home side is the away team
        ("planned", (2, 1), (1, 2), True),
        ("others", (2, 1), (2, 1), True),
    ],
)
def test_a_final_score_of_a_controller(
    tournament, stage, league, host, client_for, teams, sent, saved, waits
):
    match = MatchFactory(stage=stage)
    if saved:
        report_match(match, *saved)
    played = [match.home_team, match.away_team]
    if teams == "swapped":
        played.reverse()
    if teams == "others":
        played[0] = TeamFactory(league=league, name="Dora")
    token, _secret = mint(tournament, host)
    status = ControllerUpdate.Status
    event = ControllerUpdate.objects.create(
        tournament=tournament,
        token=token,
        event_id="final",
        source="gc",
        session="s",
        seq=1,
        sent_at=timezone.now(),
        payload={"score": {"home": sent[0], "away": sent[1]}},
        match=match,
        home_team=played[0],
        away_team=played[1],
        status=status.OTHER_TEAMS if teams == "others" else status.APPLIED,
        is_final=True,
        final_state=ControllerUpdate.Final.STAGED,
    )

    page = reverse("tournament:dashboard", args=[tournament.slug])
    title = f"A final score of match {match.code} from the game controller waits for you"
    organizer = client_for("host")
    assert title not in organizer.get(page).content.decode()  # the referee may still send theirs
    ControllerUpdate.objects.filter(pk=event.pk).update(received_at=timezone.now() - 6 * MINUTE)
    text = organizer.get(page).content.decode()
    assert (title in text) == waits
    if teams == "others":
        assert "Dora and" in text
    assert title not in client_for("soccer.committee").get(page).content.decode()
