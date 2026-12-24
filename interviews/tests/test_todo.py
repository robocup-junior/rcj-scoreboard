"""The dashboard to-do asks for what a league's interview lacks."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from interviews.models import InterviewAssignment, InterviewScore
from interviews.rubric import sync_interview_rubric
from interviews.status import team_rows
from interviews.tests.factories import RUBRIC, InterviewFactory, interviewer_user
from tests.helpers import give_permission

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

    # A declared conflict stops counting: the team is short again, on the Status tab too.
    InterviewScore.objects.create(
        interview=interview, team=teams[0], interviewer=user, conflict_declared_at=timezone.now()
    )
    assert "1 SO team has fewer than 1 interviewer" in _dashboard(host_client, tournament)
    assert {row["team"]: row["short"] for row in team_rows(interview)} == {
        teams[0]: True,
        teams[1]: False,
    }
