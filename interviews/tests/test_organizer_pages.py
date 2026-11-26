"""What organizers do on the Interviews page: add and edit a league's interview, assign
interviewers, read a team's scores and comments, and reopen a submitted score."""

import json
import re

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.tests.factories import staff_client
from interviews.models import Interview, InterviewAssignment, InterviewScore
from interviews.tests.factories import InterviewTemplateFactory, interviewer_user, score_by_title

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"interviews:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _settings(**changes):
    form = {
        "name": "Team interview",
        "description": "",
        "interviewers_per_team": "2",
        "duration_minutes": "15",
        "teams_per_interview": "1",
        "buffer_before_minutes": "0",
        "buffer_after_minutes": "0",
        "counts_toward_ranking": "on",
    }
    return {**form, **changes}


def test_organizer_adds_an_interview_from_a_template_and_edits_it(
    organizer_client, tournament, league
):
    InterviewTemplateFactory(tournament=tournament, name="Lab talk")
    template = InterviewTemplateFactory(tournament=tournament, name="Poster talk")
    hub = organizer_client.get(_url("hub", tournament)).content.decode()
    assert f'<option value="{template.pk}">From template: Poster talk</option>' in hub

    organizer_client.post(
        _url("interview_add", tournament), {"league": league.pk, "template": template.pk}
    )

    interview = Interview.objects.get(league=league)
    assert interview.name == "Poster talk"
    assert [b.title for b in interview.review_blocks.all()] == ["Robot", "Team"]
    assert "Poster talk" in organizer_client.get(_url("hub", tournament)).content.decode()

    rubric = [
        {
            "client_key": "talk",
            "title": "Talk",
            "weight": 1,
            "questions": [
                {"client_key": "clear", "title": "Clarity", "scale_least": 0, "scale_most": 5}
            ],
        }
    ]
    response = organizer_client.post(
        _url("interview_edit", tournament, pk=interview.pk),
        _settings(interviewers_per_team="3", mix_leagues="on", rubric_json=json.dumps(rubric)),
    )

    assert response.status_code == 302
    interview.refresh_from_db()
    assert (interview.interviewers_per_team, interview.mix_leagues) == (3, True)
    assert [b.title for b in interview.review_blocks.all()] == ["Talk"]
    assert "Max 5 points" in organizer_client.get(_url("hub", tournament)).content.decode()


def test_only_hosts_edit_a_template_for_everyone(organizer_client, host, tournament):
    template = InterviewTemplateFactory(tournament=tournament, name="Shared", audience="")
    edit = _url("template_edit", tournament, pk=template.pk)

    assert organizer_client.post(edit, _settings(name="Mine")).status_code == 404
    assert "Shared" not in organizer_client.get(_url("templates", tournament)).content.decode()

    organizer_client.force_login(host)
    assert organizer_client.post(edit, _settings(name="Ours")).status_code == 302
    template.refresh_from_db()
    assert template.name == "Ours"


def test_hosts_open_interviews_of_every_sport_from_the_sidebar(host_client, tournament, league):
    LeagueFactory(tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue")
    hub = _url("hub", tournament)
    dashboard = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))

    assert re.search(
        rf'href="{hub}">\s*<span class="icon">✎</span><span>Interviews</span>',
        dashboard.content.decode(),
    )
    body = host_client.get(hub).content.decode()
    assert "Infrared" in body and "Rescue Line" in body


def test_invalid_settings_are_rejected_with_a_message(organizer_client, tournament, interview):
    response = organizer_client.post(
        _url("interview_edit", tournament, pk=interview.pk), _settings(teams_per_interview="5")
    )

    assert response.status_code == 400
    assert "less than or equal to 4" in response.content.decode()
    interview.refresh_from_db()
    assert interview.teams_per_interview == 1


def test_assign_gives_each_team_its_number_of_interviewers(organizer_client, tournament, interview):
    teams = [TeamFactory(league=interview.league) for _ in range(3)]
    for _ in range(3):
        interviewer_user(tournament)

    organizer_client.post(
        _url("assignments", tournament), {"action": "assign", "interview": interview.pk}
    )

    for team in teams:
        assert InterviewAssignment.objects.filter(interview=interview, team=team).count() == 2


def test_the_team_page_shows_comments_to_the_committee_only(
    client, organizer_client, tournament, interview, interviewer
):
    team = TeamFactory(league=interview.league)
    block = interview.review_blocks.get(title="Robot")
    score_by_title(
        interview,
        team,
        interviewer,
        {"Design": 5},
        comments={str(block.pk): "Neat wiring", "overall": "Great team"},
    )
    url = _url("team", tournament, pk=interview.pk, team_pk=team.pk)

    page = organizer_client.get(url).content.decode()
    assert "Neat wiring" in page and "Great team" in page

    client.force_login(interviewer)
    assert client.get(url).status_code == 403
    rescue = staff_client(client, tournament, "rescue.committee")
    LeagueFactory(tournament=tournament, league_type="rescue")
    assert rescue.get(url).status_code == 404


def test_reopen_makes_a_submitted_score_editable_again(
    organizer_client, tournament, interview, interviewer
):
    team = TeamFactory(league=interview.league)
    score_by_title(interview, team, interviewer, {"Design": 5})

    organizer_client.post(
        _url("score_reopen", tournament, pk=interview.pk, team_pk=team.pk),
        {"interviewer": interviewer.pk},
    )

    assert InterviewScore.objects.get(team=team).submitted_at is None
    page = organizer_client.get(_url("team", tournament, pk=interview.pk, team_pk=team.pk))
    assert "In progress" in page.content.decode()


def test_new_interview_creates_an_empty_one_next_to_the_first(
    organizer_client, tournament, league, interview
):
    response = organizer_client.post(_url("interview_add", tournament), {"league": league.pk})
    organizer_client.post(_url("interview_add", tournament), {"league": league.pk})

    second, third = Interview.objects.filter(league=league).exclude(pk=interview.pk).order_by("pk")
    assert (second.name, third.name) == ("Interview 2", "Interview 3")
    assert response.url == _url("interview_edit", tournament, pk=second.pk)
    assert second.review_blocks.count() == 0
    hub = organizer_client.get(_url("hub", tournament)).content.decode()
    assert hub.count("Interview 2") >= 1 and interview.name in hub


def test_an_assigned_interviewer_who_lost_the_role_is_tagged(
    organizer_client, tournament, interview
):
    from tests.helpers import permission_assignments

    team = TeamFactory(league=interview.league)
    kept, lapsed = interviewer_user(tournament), interviewer_user(tournament)
    for user in (kept, lapsed):
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)
    permission_assignments(tournament, lapsed).delete()

    page = organizer_client.get(_url("assignments", tournament)).content.decode()

    assert page.count("no Interviewer role") == 1
