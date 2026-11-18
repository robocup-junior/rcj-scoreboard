"""Copying a tournament brings its interviews; the dashboard to-do asks for what they lack."""

import datetime

import pytest
from django.urls import reverse

from core.models import Tournament
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from interviews.models import Interview, InterviewAssignment, InterviewScore
from interviews.tests.factories import (
    InterviewFactory,
    InterviewTemplateFactory,
    interviewer_user,
    score_by_title,
)

pytestmark = pytest.mark.django_db


def test_copying_a_tournament_brings_interview_settings_and_rubric_but_no_scores(client):
    from core.tests.factories import RegionAdminFactory

    source = TournamentFactory(
        slug="last-year", start_date=datetime.date(2025, 7, 1), end_date=datetime.date(2025, 7, 3)
    )
    league = LeagueFactory(tournament=source, name="Soccer Infrared", abbrev="SIR")
    template = InterviewTemplateFactory(tournament=source, name="Our interview")
    interview = InterviewFactory(
        league=league, template=template, name="Team talk", interviewers_per_team=3
    )
    team = TeamFactory(league=league)
    score_by_title(
        interview, team, interviewer_user(source), {"Design": 5}, comments={"overall": "x"}
    )

    client.force_login(RegionAdminFactory(region=source.region).user)
    client.post(
        reverse("core:tournament_create"),
        {
            "name": "This Year",
            "slug": "this-year",
            "region": source.region,
            "start_date": "2026-08-10",
            "end_date": "2026-08-12",
            "timezone": "Europe/Bratislava",
            "description": "",
            "start_from": "rcj-standard",
            "copy_from": "last-year",
        },
    )

    copy = Interview.objects.get(league__tournament__slug="this-year")
    assert (copy.league.name, copy.name, copy.interviewers_per_team) == (
        "Soccer Infrared",
        "Team talk",
        3,
    )
    assert copy.template.name == "Our interview"
    assert copy.template.tournament == Tournament.objects.get(slug="this-year")
    assert [q.title for b in copy.review_blocks.all() for q in b.questions.all()] == [
        "Design",
        "Code",
        "Teamwork",
    ]
    assert not InterviewAssignment.objects.filter(interview=copy).exists()
    assert not InterviewScore.objects.filter(interview=copy).exists()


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

    body = _dashboard(host_client, tournament)
    assert "The SO interview has no rubric" in body
    assert "No interviewers for soccer" in body

    from interviews.rubric import sync_interview_rubric
    from interviews.tests.factories import RUBRIC

    sync_interview_rubric(interview, RUBRIC)
    user = interviewer_user(tournament)
    body = _dashboard(host_client, tournament)
    assert "has no rubric" not in body and "No interviewers" not in body
    assert "2 SO teams have fewer than 1 interviewer" in body

    for team in teams:
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)
    assert "fewer than" not in _dashboard(host_client, tournament)
