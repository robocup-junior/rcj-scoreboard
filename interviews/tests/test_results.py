"""What interviewers' scores give a team on the Ranking page."""

from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory
from interviews.models import InterviewAssignment
from interviews.tests.factories import interviewer_user, score_by_title

pytestmark = pytest.mark.django_db


def test_a_team_result_is_the_average_of_submitted_scores_only(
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


def test_a_team_value_is_the_mean_over_the_counting_interviews(interview, tournament):
    from interviews.ranking import interview_counts, interview_values
    from interviews.tests.factories import InterviewFactory

    team = TeamFactory(league=interview.league)
    second = InterviewFactory(league=interview.league)
    ignored = InterviewFactory(league=interview.league, counts_toward_ranking=False)
    ann = interviewer_user(tournament)
    score_by_title(interview, team, ann, {"Design": 6, "Code": 6, "Teamwork": 10})  # 22 of 22
    score_by_title(second, team, ann, {"Design": 0, "Code": 0, "Teamwork": 0})  # 0 of 22
    score_by_title(ignored, team, ann, {"Design": 6, "Code": 6, "Teamwork": 10})

    assert interview_counts(interview.league)
    assert interview_values(interview.league) == {team.pk: Decimal("50.00")}
    missing = TeamFactory(league=interview.league)  # no score in the second interview: 0 there
    score_by_title(interview, missing, ann, {"Design": 6, "Code": 6, "Teamwork": 10})
    assert interview_values(interview.league)[missing.pk] == Decimal("50.00")
    second.counts_toward_ranking = False
    second.save()
    assert interview_values(interview.league) == {
        team.pk: Decimal("100.00"),
        missing.pk: Decimal("100.00"),
    }


def test_an_interview_without_a_rubric_shows_one_line_instead_of_a_table(
    organizer_client, tournament, league
):
    from interviews.tests.factories import InterviewFactory

    TeamFactory(league=league)
    InterviewFactory(league=league, rubric=[])

    url = reverse("soccer:ranking_interviews", kwargs={"slug": tournament.slug})
    page = organizer_client.get(url).content.decode()

    assert "No rubric yet: this interview gives no points." in page
    assert "no score" not in page
