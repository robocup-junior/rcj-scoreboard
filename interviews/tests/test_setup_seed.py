"""The interviews demo seed: what it creates, run twice, and its refusals."""

import io

import pytest
from django.core.management import CommandError, call_command

from core.tests.factories import LeagueFactory, TeamFactory
from interviews.models import Interview, InterviewAssignment, InterviewScore

pytestmark = pytest.mark.django_db


def _seed(tournament):
    call_command("seed_interviews_demo", slug=tournament.slug, force=True, stdout=io.StringIO())


def _counts():
    return (
        Interview.objects.count(),
        InterviewAssignment.objects.count(),
        InterviewScore.objects.count(),
        InterviewScore.objects.filter(submitted_at__isnull=False).count(),
    )


def test_seed_fills_both_sports_and_a_second_run_creates_nothing_new(tournament):
    for abbrev, sport in (("SO", "soccer"), ("RE", "rescue")):
        league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=sport)
        for _ in range(3):
            TeamFactory(league=league)

    _seed(tournament)
    interviews, assignments, scores, submitted = _counts()
    assert interviews == 2
    assert assignments == 2 * 3 * 2  # two interviewers for each of three teams, per league
    assert 0 < submitted < scores < assignments  # submitted, drafts and not started

    _seed(tournament)
    assert _counts() == (interviews, assignments, scores, submitted)


def test_seed_refuses_an_archived_tournament(tournament):
    tournament.is_archived = True
    tournament.save()
    with pytest.raises(CommandError, match="archived"):
        _seed(tournament)
