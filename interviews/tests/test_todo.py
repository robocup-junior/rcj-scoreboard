"""The dashboard to-do asks for what a league's interview lacks."""

import datetime
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import Person, Stage, TodoDismissal, tournament_tz
from core.scopes import staff_snapshot
from core.setup.todo import TodoContext, can_dismiss, tournament_todo, visible_items
from core.setup.todo_rules import Value, save_rule
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from interviews import todo
from interviews.models import InterviewAssignment
from interviews.templates_lib import sync_interview_rubric
from interviews.tests.factories import (
    RUBRIC,
    InterviewFactory,
    interview_item,
    interviewer_user,
    score_by_title,
)
from interviews.todo import own_items, personal_items
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import event, give_permission

pytestmark = pytest.mark.django_db


def _dashboard(host_client, tournament):
    return host_client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()


def test_the_todo_asks_for_a_rubric_interviewers_and_assignments_until_done(
    host_client, tournament
):
    league = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    teams = [TeamFactory(league=league) for _ in range(2)]
    interview = InterviewFactory(league=league, rubric=[], interviewers_per_team=1)
    give_permission(UserFactory(), tournament, "soccer.committee")

    body = _dashboard(host_client, tournament)
    assert "The SO interview has no rubric" in body
    assert "No interviewers for soccer" in body  # the committee is not who "Assign" spreads

    sync_interview_rubric(interview, RUBRIC)
    user = interviewer_user(tournament)
    body = _dashboard(host_client, tournament)
    assert "has no rubric" not in body and "No interviewers" not in body
    assert "2 SO teams have fewer than 1 interviewer" in body

    for team in teams:
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)
    assert "fewer than" not in _dashboard(host_client, tournament)


# --- What the calendar and the scores say ------------------------------------------------


QUARTER = datetime.timedelta(minutes=15)


def _at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=tournament_tz(tournament)
    )


def _items(user, tournament, now):
    """What ``user`` sees on the to-do list at ``now``."""
    staff = staff_snapshot(user, tournament)
    grouped = tournament_todo(tournament, staff=staff, user=user, now=now)
    return visible_items([item for items in grouped.values() for item in items], staff)


def _titles(user, tournament, now):
    return [item.title for item in _items(user, tournament, now)]


def _found(titles, text):
    return [title for title in titles if text in title]


@pytest.fixture
def scheduled(tournament, league):
    """Teams One and Two with one interviewer each side of a 10:00 to 10:15 interview of One."""
    one, two = (TeamFactory(league=league, name=name) for name in ("One", "Two"))
    interview = InterviewFactory(league=league, interviewers_per_team=2)
    users = [interviewer_user(tournament) for _ in range(2)]
    for team in (one, two):
        for user in users:
            InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)
    item = interview_item(interview, [one], _at(tournament, 10), users=users)
    return {"interview": interview, "one": one, "two": two, "users": users, "item": item}


def test_a_missing_score_is_asked_from_the_interviewer_first_and_the_organizers_later(
    tournament, league, host, scheduled
):
    """One rule, two readers: the interviewer ten minutes after the scheduled end (to-do list,
    Home and My interviews, and the message), the organizers after an hour, each by its own
    setting; a submitted score ends it for that person, a moved interview asks again, and an
    interview entered by hand is not seen."""
    w = scheduled
    interview, one, (first, second) = w["interview"], w["one"], w["users"]
    interview_item(interview, [w["two"]], _at(tournament, 9), linked=False)
    end = w["item"].ends_at

    def minutes(n):
        return end + datetime.timedelta(minutes=n)

    assert own_items(first, tournament, minutes(9)) == []
    assert not _found(_titles(host, tournament, minutes(9)), "Score ")

    (mine,) = own_items(first, tournament, minutes(10))
    # The day and the zone are named (Europe/London in winter or summer).
    assert re.fullmatch(
        r"Score One: the interview ended \w{3} \d+ \w{3} 10:15 (GMT|BST)", mine.title
    )
    assert mine.url == reverse(
        "interviews:score", kwargs={"slug": tournament.slug, "pk": interview.pk, "team_pk": one.pk}
    )
    assert [item.key for item in _items(first, tournament, minutes(10))] == [mine.key]

    # Dismissing takes the right to set up this league: neither the interviewer has it nor a
    # committee of another sport who interviews here.
    def may_dismiss(user):
        return can_dismiss(staff_snapshot(user, tournament), mine)

    other = "rescue" if league.league_type == "soccer" else "soccer"
    assert not may_dismiss(first)
    give_permission(first, tournament, f"{other}.committee")
    assert not may_dismiss(first)
    give_permission(first, tournament, f"{league.league_type}.committee")
    assert may_dismiss(first) and may_dismiss(host)
    assert not _found(_titles(host, tournament, minutes(59)), "missing after")
    assert _found(_titles(host, tournament, minutes(60)), "missing after") == [
        "2 interview scores in IR are missing after the interview"
    ]

    score_by_title(interview, one, first, {}, assign=False)
    assert own_items(first, tournament, minutes(60)) == []
    assert _found(_titles(host, tournament, minutes(60)), "missing after") == [
        "1 interview score in IR is missing after the interview"
    ]
    ctx = TodoContext.load(tournament, staff=staff_snapshot(host, tournament), now=minutes(60))
    assert {user: [i.title for i in found] for user, found in personal_items(ctx).items()} == {
        second.pk: [mine.title]
    }

    # The settings: the interviewer's to-do off, the organizers' after two hours.
    save_rule(tournament, "interview_score_own", Value(False, 600), by=host)
    save_rule(tournament, "interview_score_missing", Value(True, 7200), by=host)
    assert own_items(second, tournament, minutes(60)) == []
    assert not _found(_titles(host, tournament, minutes(119)), "missing after")

    def missing(now):
        (item,) = [i for i in _items(host, tournament, now) if "missing after" in i.title]
        return item

    # The organizers' to-do has one key per score, with the scheduled end in it.
    late = missing(minutes(120))
    assert late.covers == (
        f"league:{league.pk}:interview_score_missing:{interview.pk}:{one.pk}:{second.pk}:"
        f"{end.astimezone(datetime.UTC):%Y%m%dT%H%M}",
    )
    save_rule(tournament, "interview_score_own", Value(True, 0), by=host)
    (again,) = own_items(second, tournament, minutes(0))
    TodoDismissal.objects.create(tournament=tournament, key=late.covers[0])
    assert missing(minutes(120)).dismissed
    # Dismissed by the organizers (the interview did not take place, say): the interviewer is
    # no longer asked either, on the to-do list, on Home and My interviews, or by message.
    assert own_items(second, tournament, minutes(120)) == []
    assert not _found(_titles(second, tournament, minutes(120)), "Score ")
    ctx = TodoContext.load(tournament, staff=staff_snapshot(host, tournament), now=minutes(120))
    assert personal_items(ctx) == {}

    w["item"].starts_at, w["item"].ends_at = _at(tournament, 11), _at(tournament, 11, 15)
    w["item"].save()
    assert own_items(second, tournament, _at(tournament, 11)) == []
    (moved,) = own_items(second, tournament, _at(tournament, 11, 15))
    assert moved.key != again.key
    # The moved interview is asked for again, also of the organizers who dismissed the first.
    assert not missing(_at(tournament, 13, 15)).dismissed


def test_the_todo_asks_for_times_names_conflicts_and_reopen_requests(
    tournament, league, host, scheduled
):
    w = scheduled
    interview, one, two, (first, second) = w["interview"], w["one"], w["two"], w["users"]
    now = _at(tournament, 8)

    def titles():
        return _titles(host, tournament, now)

    def dismissed(text):
        """Whether the to-do with ``text`` is dismissed, after dismissing what it covers now."""
        (item,) = [i for i in _items(host, tournament, now) if text in i.title]
        for key in item.covers:
            TodoDismissal.objects.get_or_create(tournament=tournament, key=key)
        (again,) = [i for i in _items(host, tournament, now) if text in i.title]
        return item.dismissed, again.dismissed

    # Team Two has no time; before the Schedule step gave any team one, nothing is asked.
    assert _found(titles(), "no interview time") == ["1 IR team has no interview time"]
    # A dismissal counts for the teams it was made for: the next team brings the to-do back.
    assert dismissed("no interview time") == (False, True)
    TeamFactory(league=league, name="Three")
    assert dismissed("2 IR teams have no interview time") == (False, True)
    assert not _found(_titles(host, tournament, _at(tournament, 11)), "people who no longer")
    interview.calendar_items.clear()
    assert not _found(titles(), "no interview time")
    interview.calendar_items.add(w["item"])

    # A conflict the site finds leaves One with one interviewer of two, until it is confirmed.
    assert not _found(titles(), "because of a conflict")
    one.contacts.create(email=first.email)
    assert _found(titles(), "because of a conflict") == [
        "1 IR team has fewer than 2 interviewers because of a conflict"
    ]
    assert dismissed("because of a conflict") == (False, True)
    other = two.contacts.create(email=second.email)
    assert dismissed("2 IR teams have fewer than 2 interviewers because of a conflict") == (
        False,
        True,
    )
    other.delete()
    confirmed = InterviewAssignment.objects.get(team=one, interviewer=first)
    confirmed.conflict_confirmed = True
    confirmed.save()
    assert not _found(titles(), "because of a conflict")

    # The calendar item still names someone who no longer interviews the team.
    assert not _found(titles(), "people who no longer")
    InterviewAssignment.objects.filter(team=one, interviewer=second).delete()
    assert _found(titles(), "people who no longer") == [
        "1 IR interview on the calendar names people who no longer interview the team"
    ]

    # A request to reopen: each request is dismissed on its own.
    score = score_by_title(interview, two, first, {}, assign=False)
    assert not _found(titles(), "ask")
    score.reopen_requested_at = now
    score.save()
    (asked,) = [i for i in _items(host, tournament, now) if "asks to change" in i.title]
    assert asked.title == "1 interviewer asks to change a submitted score in IR"
    assert (asked.required, asked.since) == (False, now)
    TodoDismissal.objects.create(tournament=tournament, key=asked.covers[0])
    (asked,) = [i for i in _items(host, tournament, now) if "asks to change" in i.title]
    assert asked.dismissed
    score.reopen_requested_at = now + datetime.timedelta(minutes=5)
    score.save()
    (asked,) = [i for i in _items(host, tournament, now) if "asks to change" in i.title]
    assert not asked.dismissed
    # An older request that was refused does not bring the open one forward.
    older = score_by_title(
        interview, two, second, {}, assign=False, reopen_requested_at=now - QUARTER
    )
    (asked,) = [i for i in _items(host, tournament, now) if "ask to change" in i.title]
    assert asked.since == older.reopen_requested_at
    (refused,) = [key for key in asked.covers if f":interview_reopen:{older.pk}:" in key]
    TodoDismissal.objects.create(tournament=tournament, key=refused)
    (asked,) = [i for i in _items(host, tournament, now) if "ask to change" in i.title]
    assert asked.since == score.reopen_requested_at


def _beside(w, t, name, team, start=None):
    """A calendar item of ``team`` at the time of the interview (or at ``start``)."""
    start = start or w["item"].starts_at
    return event(t, name=name, teams=[team], starts_at=start, ends_at=start + QUARTER)


def _other_item(w, t, league):
    _beside(w, t, "Photos", w["one"])
    return "One is also in Photos"


def _interviewer_item(w, t, league):
    _beside(w, t, "Briefing", w["two"]).staff_users.add(w["users"][0])
    return "also runs Briefing"


def _interviewer_referees(w, t, league):
    match = MatchFactory(stage=StageFactory(league=league), scheduled_start=w["item"].starts_at)
    person = Person.objects.get(tournament=t, user=w["users"][0])
    MatchRefereeFactory(match=match, referee=RefereeFactory(tournament=t, person=person))
    return "referees"


def _interviewer_own_team(w, t, league):
    match = MatchFactory(stage=StageFactory(league=league), scheduled_start=w["item"].starts_at)
    match.home_team.contacts.create(email=w["users"][0].email)
    return "'s team plays"


def _team_run(w, t, league):
    rescue = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    team = TeamFactory(league=rescue, name="Rho")
    interview_item(InterviewFactory(league=rescue), [team], w["item"].starts_at)
    RescueRunFactory(
        stage=StageFactory(
            league=rescue, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
        ),
        start_time=w["item"].starts_at,
        team=team,
    )
    return "Rho has a Rescue run"


def _team_match(w, t, league):
    MatchFactory(
        stage=StageFactory(league=league), home_team=w["one"], scheduled_start=w["item"].starts_at
    )


@pytest.mark.parametrize(
    "overlap",
    [
        _other_item,
        _interviewer_item,
        _interviewer_referees,
        _interviewer_own_team,
        _team_run,
        _team_match,
    ],
)
def test_an_interview_that_overlaps_another_duty_is_a_todo(
    tournament, league, host, scheduled, overlap
):
    """The calendar's own warnings, but the team's soccer match (the soccer to-do's) and rooms;
    each overlap has its own dismissal key."""
    now = _at(tournament, 8)
    assert not _found(_titles(host, tournament, now), "overlap")

    said = overlap(scheduled, tournament, league)

    found = [item for item in _items(host, tournament, now) if "overlap" in item.title]
    if said is None:
        assert found == []
        return
    (item,) = found
    code = "RL" if overlap is _team_run else "IR"
    assert item.title == f"1 {code} interview overlaps something else"
    assert said in item.hint
    assert len(item.covers) == 1
    assert item.due == scheduled["item"].starts_at
    # Over: nothing is left to move.
    assert not _found(_titles(host, tournament, _at(tournament, 12)), "overlap")


def test_the_interview_todos_ask_no_more_for_many_interviewers_than_for_one(
    tournament, league, host, scheduled
):
    w = scheduled
    staff = staff_snapshot(host, tournament)
    now = w["item"].ends_at + datetime.timedelta(hours=2)
    later = _at(tournament, 15)
    _beside(w, tournament, "Briefing", w["one"], later).staff_users.add(w["users"][0])
    interview_item(w["interview"], [w["two"]], later, users=w["users"])

    def count():
        with CaptureQueriesContext(connection) as queries:
            ctx = TodoContext.load(tournament, staff=staff, user=host, now=now)
            found = todo.items(league, ctx)
        assert _found([item.title for item in found], "overlap")
        assert _found([item.title for item in found], "missing after")
        return len(queries)

    few = count()
    for n in range(4):
        team = TeamFactory(league=league, name=f"More {n}")
        users = [interviewer_user(tournament) for _ in range(2)]
        team.contacts.create(email=users[0].email)  # a conflict the site finds
        for user in users:
            InterviewAssignment.objects.create(
                interview=w["interview"], team=team, interviewer=user
            )
        interview_item(w["interview"], [team], later, users=users)
        interview_item(w["interview"], [team], _at(tournament, 9), users=users)
    assert count() == few
