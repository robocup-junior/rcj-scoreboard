"""What interviewers' scores give a team on the Ranking page, and who "Assign" picks."""

from decimal import Decimal

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory
from interviews.assign import apply_proposal, build_proposal
from interviews.models import InterviewAssignment, InterviewQuestion
from interviews.ranking import interview_counts, interview_values
from interviews.tests.factories import interviewer_user, score_by_title

pytestmark = pytest.mark.django_db


def test_a_team_result_is_the_average_of_submitted_scores_only(interview, tournament):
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

    # (5 + 3 + 8) of 22 points.
    assert interview_values(interview.league) == {team.pk: Decimal("72.73")}
    assert interview_counts(interview.league)


def test_lowering_a_question_scale_caps_the_scores_given_before(interview, tournament):
    team = TeamFactory(league=interview.league)
    score_by_title(interview, team, interviewer_user(tournament), {"Teamwork": 10})
    teamwork = InterviewQuestion.objects.get(title="Teamwork")
    teamwork.scale_most = 4
    teamwork.save()

    # Teamwork gives at most 4 of now 16 points.
    assert interview_values(interview.league) == {team.pk: Decimal("25.00")}


def test_an_interview_off_the_ranking_or_without_rubric_does_not_count(interview):
    interview.counts_toward_ranking = False
    interview.save()
    assert not interview_counts(interview.league)
    interview.counts_toward_ranking = True
    interview.save()
    interview.review_blocks.all().delete()
    assert not interview_counts(interview.league)


def test_assign_gives_every_team_distinct_interviewers_without_conflicts(interview, tournament):
    teams = [TeamFactory(league=interview.league) for _ in range(3)]
    conflicted, *others = (interviewer_user(tournament) for _ in range(3))
    score_by_title(
        interview, teams[0], conflicted, {}, submitted=False, assign=False,
        conflict_declared_at=timezone.now(),
    )  # fmt: skip
    interviewer_user(tournament, "rescue")  # another sport's interviewer is never picked

    apply_proposal(interview, build_proposal(interview))

    assigned = {team: set() for team in teams}
    for row in InterviewAssignment.objects.filter(interview=interview):
        assigned[row.team].add(row.interviewer)
    assert all(len(people) == 2 for people in assigned.values())
    assert assigned[teams[0]] == set(others)
    assert all(people <= {conflicted, *others} for people in assigned.values())
