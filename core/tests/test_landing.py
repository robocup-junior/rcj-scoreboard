"""Where a user lands after signing in, and the home page's review line."""

import datetime

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.models import TodoDismissal, TournamentMembership
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import (
    OrganizerRequestFactory,
    PersonFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
    make_rescue_league,
)
from core.web.landing import interview_todo_lines, post_login_url
from documents.tests.factories import (
    ReviewerFactory,
)
from interviews.models import InterviewAssignment
from interviews.tests.factories import InterviewFactory, interview_item, interviewer_user
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def _member(user, league, kind="member"):
    team = TeamFactory(league=league)
    team.contacts.create(email=user.email.upper(), kind=kind)
    return team


def test_a_member_of_one_team_lands_in_the_portal_and_anyone_else_on_the_dashboard():
    """Any other role or link: the dashboard of the user's one non-archived tournament, active
    or not; with two own tournaments, none left or only an archived one: Home."""
    from documents.portal import portal_url

    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    dashboard = _dashboard(tournament)
    home = settings.LOGIN_REDIRECT_URL

    user = UserFactory()
    team = _member(user, league)  # stored upper-case: still the user's row
    assert post_login_url(user) == portal_url(team)

    def other(case):
        user = UserFactory()
        team = _member(user, league, kind="mentor" if case == "mentor" else "member")
        if case == "one_tournament":
            TeamFactory(league=league, name="Other").contacts.create(email=user.email)
        elif case == "referee":
            RefereeFactory(tournament=tournament, person__user=user)
        elif case == "volunteer":
            PersonFactory(tournament=tournament, user=user, email=user.email)
        elif case == "request":
            make_applicant(tournament=tournament, user=user)
        elif case == "organizer request":
            OrganizerRequestFactory(requester=user)
        elif case == "host":
            TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
        elif case == "grant":
            give_permission(user, tournament, "rescue.judge")
        elif case == "reviewer":
            ReviewerFactory(user=user, league=league)
        elif case == "admin":
            user.is_superuser = True
            user.save()
        elif case == "removed":
            team.contacts.all().delete()
        return user

    for case, expected in (
        ("mentor", dashboard),
        ("one_tournament", dashboard),
        ("referee", dashboard),
        ("volunteer", dashboard),
        ("request", home),  # an application and a team: Home shows both
        ("organizer request", dashboard),
        ("host", dashboard),
        ("grant", dashboard),
        ("reviewer", dashboard),
        ("admin", dashboard),
        ("removed", home),
    ):
        assert post_login_url(other(case)) == expected, case

    two = UserFactory()
    _member(two, league)
    _member(two, make_rescue_league(TournamentFactory(), abbrev="RSC"))
    assert post_login_url(two) == home, "two tournaments"
    for case in ("past", "archived"):
        gone = TournamentFactory()
        if case == "archived":
            gone.is_archived = True
        else:
            gone.start_date = gone.end_date = datetime.date(2020, 1, 1)
        gone.save()
        user = UserFactory()
        _member(user, make_rescue_league(gone))
        assert post_login_url(user) == (home if case == "archived" else _dashboard(gone)), case


def _event(days, **fields):
    """A one-day tournament ``days`` from today."""
    day = timezone.now().date() + datetime.timedelta(days=days)
    return TournamentFactory(start_date=day, end_date=day, **fields)


def test_app_start_goes_to_my_schedule_of_the_current_tournament(client):
    url = reverse("core:app_start")
    assert url == "/app/"
    assert client.get(url)["Location"] == "/accounts/login/?next=/app/"

    user = UserFactory()
    client.force_login(user)
    assert client.get(url)["Location"] == settings.LOGIN_REDIRECT_URL  # referees nowhere

    # Each one goes before those above it; the archived and the hosted one never win.
    RefereeFactory(tournament=_event(0, is_archived=True), person__user=user)
    TournamentMembershipFactory(user=user, tournament=_event(0), role="host")
    for days in (-30, 40, 20, 0):
        tournament = _event(days)
        RefereeFactory(tournament=tournament, person__user=user)
        target = client.get(url)["Location"]
        assert target == reverse("tournament:my_matches", kwargs={"slug": tournament.slug})
    assert client.get(target).status_code == 200


def test_the_home_line_of_an_interviewer_says_how_many_interviews_are_over(tournament, league):
    """Of the teams still to score, those whose interview ended longer ago than the setting
    (ten minutes): the interviewer's own to-do items, not a second rule."""
    user = interviewer_user(tournament)
    interview = InterviewFactory(league=league, interviewers_per_team=1)
    now = timezone.now()
    for minutes_ago in (90, 20, -30):
        team = TeamFactory(league=league)
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)
        interview_item(
            interview, [team], now - datetime.timedelta(minutes=minutes_ago), users=[user]
        )
    # An assignment left over in a sport where the user no longer scores is not counted.
    other = InterviewFactory(league=make_rescue_league(tournament), interviewers_per_team=1)
    team = TeamFactory(league=other.league)
    InterviewAssignment.objects.create(interview=other, team=team, interviewer=user)
    interview_item(other, [team], now - datetime.timedelta(minutes=40), users=[user])

    (line,) = interview_todo_lines(user)

    assert (line["count"], line["over"]) == (3, 1)

    # The organizers dismiss their missing-score line: it is not over for the interviewer either.
    ctx = TodoContext.load(tournament, staff=StaffSnapshot(everything=True), leagues=[league])
    (missing,) = [i for i in league_todo(league, ctx=ctx) if i.step == "interview_score_missing"]
    for key in missing.covers:
        TodoDismissal.objects.create(tournament=tournament, key=key)
    (line,) = interview_todo_lines(user)
    assert (line["count"], line["over"]) == (3, 0)
