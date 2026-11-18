"""The dashboard to-do asks for what a league's interview lacks."""

import pytest
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from interviews.models import InterviewAssignment
from interviews.rubric import sync_interview_rubric
from interviews.tests.factories import RUBRIC, InterviewFactory, interviewer_user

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
    StaffGrant.objects.create(user=UserFactory(), tournament=tournament, role="soccer.committee")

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
