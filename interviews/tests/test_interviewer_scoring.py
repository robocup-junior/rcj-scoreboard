"""An interviewer scores the teams assigned to them: My interviews, the score form and its
save, submit, declare-conflict and ask-to-reopen endpoints."""

import json

import pytest
from django.urls import reverse

from core.models import PendingToast
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from interviews.models import InterviewAssignment, InterviewQuestion, InterviewScore
from interviews.tests.factories import interviewer_user
from tests.helpers import give_permission, permission_assignments

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(interview, interviewer):
    team = TeamFactory(league=interview.league, name="Robo Lions")
    InterviewAssignment.objects.create(interview=interview, team=team, interviewer=interviewer)
    return team


def _url(interview, team, page="score"):
    kwargs = {"slug": interview.league.tournament.slug, "pk": interview.pk, "team_pk": team.pk}
    return reverse(f"interviews:{page}", kwargs=kwargs)


def _my(tournament):
    return reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})


def _q(title):
    return str(InterviewQuestion.objects.get(title=title).pk)


def _save(client, interview, team, key, value, kind="score"):
    body = {"kind": kind, "key": key, "value": value}
    url = _url(interview, team, "score_save")
    return client.post(url, json.dumps(body), content_type="application/json")


def _submit(client, interview, team):
    url = _url(interview, team, "score_submit")
    return client.post(url, "{}", content_type="application/json")


def test_a_score_is_refused_out_of_range_saved_submitted_and_then_final(
    interviewer_client, interview, team, tournament
):
    """One interviewer, one team, in order: an out-of-range score and a submit with missing
    answers are refused; scores and comments are saved and submitted; a submitted score takes no
    more saves, and asking to reopen toasts the committee."""
    organizer = UserFactory()
    give_permission(organizer, tournament, "soccer.committee")
    my = _my(interview.league.tournament)
    too_high = _save(interviewer_client, interview, team, _q("Design"), 7)
    assert too_high.status_code == 400
    assert too_high.json()["error"] == "Score must be between 1 and 6."
    _save(interviewer_client, interview, team, _q("Design"), 6)
    refused = _submit(interviewer_client, interview, team)
    assert refused.status_code == 400
    assert [m["title"] for m in refused.json()["missing"]] == ["Code", "Teamwork"]
    assert InterviewScore.objects.get(team=team).submitted_at is None

    robot_block = str(InterviewQuestion.objects.get(title="Design").review_block_id)
    for key, value in [(_q("Design"), 5), (_q("Code"), "4"), (_q("Teamwork"), 9)]:
        assert _save(interviewer_client, interview, team, key, value).status_code == 200
    _save(interviewer_client, interview, team, robot_block, "Clean wiring", kind="comment")
    _save(interviewer_client, interview, team, "overall", "Great team", kind="comment")
    assert "In progress (3 of 3 scored)" in interviewer_client.get(my).content.decode()

    response = _submit(interviewer_client, interview, team)

    assert response.status_code == 200
    assert response.json()["next_url"] == my
    score = InterviewScore.objects.get(team=team)
    assert score.scores == {_q("Design"): 5, _q("Code"): 4, _q("Teamwork"): 9}
    assert score.comments == {robot_block: "Clean wiring", "overall": "Great team"}
    my_page = interviewer_client.get(my).content.decode()
    assert "Submitted" in my_page and "18 of 22" in my_page
    form = interviewer_client.get(_url(interview, team)).content.decode()
    assert "You submitted this score" in form and "Clean wiring" in form

    late = _save(interviewer_client, interview, team, _q("Code"), 6)
    interviewer_client.post(_url(interview, team, "score_ask_reopen"))
    assert late.status_code == 409
    assert InterviewScore.objects.get(team=team).scores[_q("Code")] == 4
    asked = "asks to reopen their interview score of Robo Lions"
    assert PendingToast.objects.filter(recipient=organizer, text__contains=asked).exists()


def test_autosaves_are_independent_and_a_declared_conflict_takes_the_team_off_the_list(
    interviewer_client, interviewer, interview, team
):
    """Autosaves of a score and a comment are independent, the same comment is guarded; a
    conflict reason is limited to 300 characters, and once declared the team leaves the list and
    the score page is closed."""
    before = interviewer_client.get(_url(interview, team)).context["review_revisions"]
    assert before == {}
    first = _save(interviewer_client, interview, team, "overall", "First", kind="comment")
    assert first.status_code == 200
    url = _url(interview, team, "score_save")
    item = {"kind": "comment", "key": "overall", "value": "Older draft", "revision": ""}
    assert interviewer_client.post(url, item, content_type="application/json").status_code == 409
    item = {"kind": "score", "key": _q("Design"), "value": 4, "revision": ""}
    assert interviewer_client.post(url, item, content_type="application/json").status_code == 200
    score = InterviewScore.objects.get(team=team)
    assert score.comments == {"overall": "First"} and score.scores == {_q("Design"): 4}

    conflict, form = _url(interview, team, "score_conflict"), _url(interview, team)
    my = _my(interview.league.tournament)
    refused = interviewer_client.post(conflict, {"reason": "x" * 301}, follow=True)
    assert "Say why in at most 300 characters." in refused.content.decode()
    assert form in interviewer_client.get(my).content.decode()
    response = interviewer_client.post(conflict, {"reason": "My niece is on the team"})
    assert response.status_code == 302
    assert InterviewScore.objects.get(team=team).conflict_reason == "My niece is on the team"
    assert form not in interviewer_client.get(my).content.decode()
    assert interviewer_client.get(_url(interview, team)).status_code == 403


def test_only_the_assigned_interviewer_scores_a_team_and_a_removed_role_closes_the_page(
    client, interviewer_client, interviewer, interview, team, tournament
):
    assert interviewer_client.get(_url(interview, team)).status_code == 200
    permission_assignments(tournament, interviewer).delete()
    # With no role left they no longer see the tournament at all.
    assert interviewer_client.get(_url(interview, team)).status_code == 404
    assert not InterviewAssignment.objects.filter(
        interview=interview, interviewer=interviewer
    ).exists()

    client.force_login(interviewer_user(tournament))
    other_league_team = TeamFactory(league=LeagueFactory(tournament=tournament))
    assert client.get(_url(interview, team)).status_code == 403
    assert _save(client, interview, team, _q("Design"), 3).status_code == 403
    assert client.get(_url(interview, other_league_team)).status_code == 404
    assert not InterviewScore.objects.exists()

    client.force_login(UserFactory())
    assert client.get(_my(tournament)).status_code == 404
