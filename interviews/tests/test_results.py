"""What interviewers' scores give a team on the Ranking page."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory
from interviews.models import InterviewAssignment
from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_a_team_result_is_the_average_of_submitted_scores_only_and_a_rubricless_interview_gives_none(
    organizer_client, interview, tournament
):
    team, draft_only = TeamFactory(league=interview.league), TeamFactory(league=interview.league)
    ann, bob, cy, dee, eve = (interviewer_user(tournament) for _ in range(5))
    score_by_title(interview, team, ann, {"Design": 6, "Code": 2, "Teamwork": 10})
    score_by_title(interview, team, bob, {"Design": 4, "Code": 4, "Teamwork": 6})
    high = {"Design": 1, "Code": 1, "Teamwork": 0}
    score_by_title(interview, team, cy, high, submitted=False)
    score_by_title(interview, team, dee, high, conflict_declared_at=timezone.now())
    score_by_title(interview, team, eve, high)
    InterviewAssignment.objects.get(interviewer=eve).delete()  # unassigned: no longer counts
    score_by_title(interview, draft_only, ann, high, submitted=False)

    url = reverse("soccer:ranking_interviews", kwargs={"slug": tournament.slug})
    page = organizer_client.get(url).content.decode()

    assert "72.73" in page  # (5 + 3 + 8) of 22 points
    assert "no score" in page  # the team with only a draft

    other = LeagueFactory(tournament=tournament, abbrev="OT", name="Other")
    TeamFactory(league=other)
    InterviewFactory(league=other, rubric=[])
    page = organizer_client.get(url).content.decode()
    assert "No rubric yet: this interview gives no points." in page
