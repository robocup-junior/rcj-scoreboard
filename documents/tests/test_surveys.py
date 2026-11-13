"""Regression tests for the Survey / Questionnaire slice (documents/surveys.py).

Mirrors rescue/tests/test_documents.py's structure and rigor -- Survey is
structurally the same shape (a host-authored JSON question tree + a
team-facing answer form with deadline/lock gating), just tournament-scoped
instead of league-scoped and with an extra resubmission-lock dimension.
"""

import copy
import json
import pathlib
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    add_member,
    add_staff,
    make_rescue_league,
)
from documents import surveys
from documents.forms import SurveyFileUploadForm
from documents.models import Survey, SurveyAnswer, SurveyFileAnswer, validate_questions_shape
from documents.tests.factories import (
    INPUT_QUESTION,
    SurveyAnswerFactory,
    SurveyFactory,
    SurveyFileAnswerFactory,
    portal_home_url,
    setup_survey,
    team_contact,
    team_survey_url,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


EXPLANATION_QUESTION = {
    "question_id": "q_intro",
    "type": "explanationOnly",
    "title": "Read this first",
}
SCALE_QUESTION = {
    "question_id": "q_scale",
    "type": "scale",
    "title": "Confidence",
    "scale": {"least": 1, "most": 5},
}
SELECT_QUESTION = {
    "question_id": "q_select",
    "type": "select",
    "title": "Category",
    "options": [{"key": "junior", "label": "Junior"}, {"key": "senior", "label": "Senior"}],
}
FILE_QUESTION = {"question_id": "q_file", "type": "file", "title": "Team photo"}
TEAMVOTE_QUESTION = {"question_id": "q_vote", "type": "teamVote", "title": "Vote for a team"}


def _full_questions():
    return [
        copy.deepcopy(EXPLANATION_QUESTION),
        copy.deepcopy(INPUT_QUESTION),
        copy.deepcopy(SELECT_QUESTION),
        copy.deepcopy(SCALE_QUESTION),
    ]


def _upload(name="photo.jpg"):
    return SimpleUploadedFile(name, b"fake image bytes", content_type="image/jpeg")


def _list_url(tournament):
    return reverse("surveys:list", kwargs={"slug": tournament.slug})


def _edit_url(tournament, survey):
    return reverse("surveys:edit", kwargs={"slug": tournament.slug, "pk": survey.pk})


def _answers_url(tournament, survey):
    return reverse("surveys:answers", kwargs={"slug": tournament.slug, "pk": survey.pk})


# ---------------------------------------------------------------------------
# validate_questions_shape / model-layer invariants
# ---------------------------------------------------------------------------


def test_validate_questions_shape_rejects_non_list():
    assert validate_questions_shape({"not": "a list"}) == ["questions must be a JSON array."]


def test_validate_questions_shape_rejects_duplicate_question_ids():
    questions = _full_questions()
    questions[1]["question_id"] = questions[2]["question_id"]
    errors = validate_questions_shape(questions)
    assert any("duplicate question_id" in e for e in errors)


def test_validate_questions_shape_rejects_scale_without_valid_range():
    questions = [{**SCALE_QUESTION, "scale": {"least": 5, "most": 1}}]
    errors = validate_questions_shape(questions)
    assert any("scale" in e for e in errors)


def test_validate_questions_shape_rejects_select_without_options():
    questions = [{**SELECT_QUESTION, "options": []}]
    errors = validate_questions_shape(questions)
    assert any("options" in e for e in errors)


def test_validate_questions_shape_rejects_bad_teamvote_leagues():
    questions = [{**TEAMVOTE_QUESTION, "teamvote_leagues": "not-a-list"}]
    errors = validate_questions_shape(questions)
    assert any("teamvote_leagues" in e for e in errors)


def test_validate_questions_shape_accepts_teamvote_leagues_list():
    questions = [{**TEAMVOTE_QUESTION, "teamvote_leagues": [1, 2]}]
    assert validate_questions_shape(questions) == []


def test_validate_questions_shape_question_id_length_boundary():
    questions = _full_questions()
    questions[1]["question_id"] = "q" * 64
    assert validate_questions_shape(questions) == []

    questions[1]["question_id"] = "q" * 65
    errors = validate_questions_shape(questions)
    assert any("question_id" in e for e in errors)


def test_survey_save_rejects_invalid_questions_at_model_layer():
    tournament = TournamentFactory()
    now = timezone.now()
    survey = Survey(
        tournament=tournament,
        name="Bad",
        opens_at=now,
        deadline=now + timedelta(days=1),
        questions=[{"title": "no id"}],
    )
    with pytest.raises(ValidationError):
        survey.save()
    assert not Survey.objects.filter(tournament=tournament).exists()


def test_survey_save_rejects_deadline_before_opens_at():
    tournament = TournamentFactory()
    now = timezone.now()
    survey = Survey(
        tournament=tournament,
        name="Bad",
        opens_at=now,
        deadline=now - timedelta(days=1),
        questions=[],
    )
    with pytest.raises(ValidationError):
        survey.save()


# ---------------------------------------------------------------------------
# Survey.targets_team / targeted_teams -- the "both empty = tournament-wide" fix
# ---------------------------------------------------------------------------


def test_targets_team_matches_via_league():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    other_league = make_rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=other_league)
    survey = SurveyFactory(tournament=tournament, leagues=[league])

    assert survey.targets_team(team) is True
    assert survey.targets_team(other_team) is False


def test_targets_team_matches_via_explicit_team():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=league)
    survey = SurveyFactory(tournament=tournament, teams=[team])

    assert survey.targets_team(team) is True
    assert survey.targets_team(other_team) is False


def test_targets_team_both_empty_excludes_other_tournaments():
    tournament = TournamentFactory()
    other_tournament = TournamentFactory()
    other_team = TeamFactory(league=make_rescue_league(other_tournament))
    survey = SurveyFactory(tournament=tournament)

    assert survey.targets_team(other_team) is False


def test_targeted_teams_returns_whole_tournament_when_both_empty():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)
    survey = SurveyFactory(tournament=tournament)

    assert set(survey.targeted_teams()) == {team_a, team_b}


def test_targeted_teams_restricted_by_league():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    other_league = make_rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    TeamFactory(league=other_league)
    survey = SurveyFactory(tournament=tournament, leagues=[league])

    assert list(survey.targeted_teams()) == [team]


# ---------------------------------------------------------------------------
# Host: list + create (creation bound to the builder)
# ---------------------------------------------------------------------------


def test_host_can_view_survey_list(client):
    tournament = TournamentFactory(is_public=False)
    SurveyFactory(tournament=tournament, name="Kickoff")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_list_url(tournament))
    assert resp.status_code == 200
    assert b"Kickoff" in resp.content


def test_host_create_survey_redirects_to_builder(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_list_url(tournament), {"name": "New Survey"})
    survey = Survey.objects.get(tournament=tournament, name="New Survey")
    assert resp.status_code == 302
    assert resp["Location"] == _edit_url(tournament, survey)
    assert survey.opens_at is not None
    assert survey.deadline is not None
    assert survey.opens_at < survey.deadline
    assert survey.questions == []


def test_judge_forbidden_from_survey_list(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_list_url(tournament))
    assert resp.status_code == 403


def test_league_page_links_to_survey_list_for_host(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(
        reverse("rescue:league", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})
    )
    assert resp.status_code == 200
    assert _list_url(tournament).encode() in resp.content


# ---------------------------------------------------------------------------
# Host: builder
# ---------------------------------------------------------------------------


def test_host_can_save_valid_survey(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "Updated name",
            "top_description": "Please answer honestly.",
            "enabled": "on",
            "opens_at": "2026-01-01T00:00",
            "deadline": "2026-02-01T00:00",
            "leagues": [str(league.pk)],
            "questions_json": json.dumps(_full_questions()),
        },
        follow=True,
    )
    assert resp.status_code == 200
    survey.refresh_from_db()
    assert survey.name == "Updated name"
    assert survey.enabled is True
    assert list(survey.leagues.all()) == [league]
    assert survey.questions[1]["question_id"] == "q_text"


def test_host_can_target_specific_teams_via_builder(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=league)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "Targeted",
            "opens_at": "2026-01-01T00:00",
            "deadline": "2026-02-01T00:00",
            "teams": [str(team.pk)],
            "questions_json": "[]",
        },
        follow=True,
    )
    assert resp.status_code == 200
    survey.refresh_from_db()
    assert list(survey.teams.all()) == [team]
    assert survey.targets_team(team) is True
    assert survey.targets_team(other_team) is False


def test_survey_builder_renders_league_and_team_checkboxes(client):
    """Regression: the leagues/teams ModelMultipleChoiceField widget was
    once swapped to CheckboxSelectMultiple() AFTER the queryset setter
    already ran, which silently discarded the populated choices (the
    queryset setter propagates onto whatever widget instance is in
    place at that moment) -- rendering an empty, unusable checkbox list
    with no error anywhere. Assert real <input> elements for each
    league/team actually appear in the GET-rendered HTML, not just that
    a POST with an already-known pk value round-trips."""
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league, name="Zebra Squad")
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_edit_url(tournament, survey))
    html = resp.content.decode()
    assert f'value="{league.pk}"' in html
    assert f'value="{team.pk}"' in html
    assert "Zebra Squad" in html


def test_host_gets_clear_error_for_malformed_questions_json(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "X",
            "enabled": "on",
            "opens_at": "2026-01-01T00:00",
            "deadline": "2026-02-01T00:00",
            "questions_json": "{not valid",
        },
    )
    assert resp.status_code == 400
    assert b"Invalid JSON" in resp.content
    survey.refresh_from_db()
    assert survey.questions == []


def test_failed_survey_save_shows_summary_and_keeps_typed_json(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    typed = '[{"type": "nonsense"'

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "X",
            "opens_at": "2026-01-01T00:00",
            "deadline": "2026-02-01T00:00",
            "questions_json": typed,
        },
    )
    html = resp.content.decode()

    assert resp.status_code == 400
    assert "data-error-summary" in html
    assert '<a href="#id_questions_json" class="alert-link jump-link">Questions (JSON)</a>' in html
    assert "[{&quot;type&quot;: &quot;nonsense&quot;</textarea>" in html


def test_host_gets_clear_error_for_invalid_question_shape(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    questions = _full_questions()
    del questions[1]["question_id"]

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "X",
            "opens_at": "2026-01-01T00:00",
            "deadline": "2026-02-01T00:00",
            "questions_json": json.dumps(questions),
        },
    )
    assert resp.status_code == 400
    assert b"question_id" in resp.content
    survey.refresh_from_db()
    assert survey.questions == []


def test_host_gets_clear_error_for_deadline_before_opens_at(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "X",
            "opens_at": "2026-02-01T00:00",
            "deadline": "2026-01-01T00:00",
            "questions_json": "[]",
        },
    )
    assert resp.status_code == 400
    assert b"Deadline must be after" in resp.content


def test_judge_forbidden_from_survey_builder(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_edit_url(tournament, survey))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Host: answers review
# ---------------------------------------------------------------------------


def test_answers_review_shows_every_targeted_team_including_unanswered(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    answered_team = TeamFactory(league=league, name="Answered FC")
    TeamFactory(league=league, name="Silent United")
    survey = SurveyFactory(tournament=tournament, leagues=[league], questions=[INPUT_QUESTION])
    SurveyAnswerFactory(survey=survey, team=answered_team, answers={"q_text": "hello"}, fixed=True)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_answers_url(tournament, survey))
    assert resp.status_code == 200
    assert b"Answered FC" in resp.content
    assert b"Silent United" in resp.content
    assert b"hello" in resp.content


def test_answers_review_shows_teamvote_as_team_name_not_raw_pk(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    voted_for = TeamFactory(league=league, name="Voted For FC")
    survey = SurveyFactory(tournament=tournament, leagues=[league], questions=[TEAMVOTE_QUESTION])
    SurveyAnswerFactory(survey=survey, team=team, answers={"q_vote": str(voted_for.pk)})
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_answers_url(tournament, survey))
    assert resp.status_code == 200
    assert b"Voted For FC" in resp.content


def test_host_can_delete_a_team_answer(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    survey = SurveyFactory(tournament=tournament, leagues=[league], questions=[INPUT_QUESTION])
    answer = SurveyAnswerFactory(survey=survey, team=team, answers={"q_text": "hi"})
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_answers_url(tournament, survey), {"delete_team_pk": team.pk}, follow=True)
    assert resp.status_code == 200
    assert not SurveyAnswer.objects.filter(pk=answer.pk).exists()


def test_judge_forbidden_from_survey_answers(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_answers_url(tournament, survey))
    assert resp.status_code == 403


def _survey_file_url(tournament, survey, file_answer):
    return reverse(
        "surveys:answer_file",
        kwargs={"slug": tournament.slug, "pk": survey.pk, "file_pk": file_answer.pk},
    )


def _uploaded_survey_file(client, settings, tmp_path):
    """A team uploads one survey file through the portal; returns the
    tournament, survey and stored SurveyFileAnswer."""
    settings.MEDIA_ROOT = tmp_path
    tournament, _league, team, survey, contact = setup_survey(FILE_QUESTION)
    client.force_login(contact)
    client.post(
        team_survey_url(tournament, team, survey),
        {"upload_question_id": "q_file", "file": _upload(name="team.jpg")},
    )
    return tournament, survey, SurveyFileAnswer.objects.get()


def test_answers_review_links_file_to_authorized_download(client, settings, tmp_path):
    tournament, survey, file_answer = _uploaded_survey_file(client, settings, tmp_path)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    page = client.get(_answers_url(tournament, survey)).content.decode()
    url = _survey_file_url(tournament, survey, file_answer)
    assert f'href="{url}"' in page
    assert "/media/" not in page

    resp = client.get(url)
    assert resp.status_code == 200
    assert b"".join(resp.streaming_content) == b"fake image bytes"
    assert 'filename="team.jpg"' in resp["Content-Disposition"]
    resp.close()


def test_survey_file_download_denied_to_non_hosts(client, settings, tmp_path):
    tournament, survey, file_answer = _uploaded_survey_file(client, settings, tmp_path)
    url = _survey_file_url(tournament, survey, file_answer)

    assert Client().get(url).status_code == 404  # anonymous, private tournament
    client.force_login(add_staff(tournament, "rescue.judge"))
    assert client.get(url).status_code == 403


def test_survey_file_download_cross_tournament_or_survey_404(client, settings, tmp_path):
    tournament, _survey, file_answer = _uploaded_survey_file(client, settings, tmp_path)
    other = TournamentFactory(is_public=False)
    other_host = add_member(other, TournamentMembership.Role.HOST)
    other_survey = SurveyFactory(tournament=other)
    client.force_login(other_host)
    # Host of another tournament, addressing the file through their own tournament.
    assert client.get(_survey_file_url(other, other_survey, file_answer)).status_code == 404

    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    sibling_survey = SurveyFactory(tournament=tournament)
    assert client.get(_survey_file_url(tournament, sibling_survey, file_answer)).status_code == 404


# ---------------------------------------------------------------------------
# Team portal: GET gating (not-yet-open / read-only / editable)
# ---------------------------------------------------------------------------


def test_team_portal_can_get_survey_form(client):
    tournament, _league, team, survey, contact = setup_survey(INPUT_QUESTION)
    client.force_login(contact)

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 200
    assert b"Describe your team" in resp.content
    assert b'name="q_text"' in resp.content


def test_anonymous_visitor_is_sent_to_the_sign_in(client):
    tournament, _league, team, survey, _contact = setup_survey(INPUT_QUESTION)
    url = team_survey_url(tournament, team, survey)

    resp = client.get(url)

    assert resp.status_code == 302
    assert resp["Location"] == f"{reverse('accounts:login')}?next={url}"


def test_a_contact_of_another_team_gets_404(client):
    tournament, league, team, survey, _contact = setup_survey(INPUT_QUESTION)
    client.force_login(team_contact(TeamFactory(league=league)))

    assert client.get(team_survey_url(tournament, team, survey)).status_code == 404


def test_disabled_survey_gets_404(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"enabled": False}
    )
    client.force_login(contact)

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 404


def test_survey_not_targeting_team_gets_404(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    other_league = make_rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    survey = SurveyFactory(
        tournament=tournament, leagues=[other_league], questions=[INPUT_QUESTION]
    )
    contact = team_contact(team)
    client.force_login(contact)

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 404


def test_get_shows_clean_opens_on_state_before_opens_at(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"opens_at": timezone.now() + timedelta(days=1)}
    )
    client.force_login(contact)

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 200
    assert b"opens on" in resp.content.lower()
    assert b'name="q_text"' not in resp.content
    assert b"This field is required" not in resp.content


def test_host_bypasses_not_yet_open_for_get(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"opens_at": timezone.now() + timedelta(days=1)}
    )
    client.force_login(contact)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 200
    assert b'name="q_text"' in resp.content


def test_get_read_only_after_deadline(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={
            "opens_at": timezone.now() - timedelta(days=2),
            "deadline": timezone.now() - timedelta(days=1),
        },
    )
    client.force_login(contact)

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 200
    assert b'name="q_text"' not in resp.content
    assert b"read-only" in resp.content


def test_host_bypasses_read_only_deadline_for_get(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={
            "opens_at": timezone.now() - timedelta(days=2),
            "deadline": timezone.now() - timedelta(days=1),
        },
    )
    client.force_login(contact)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(team_survey_url(tournament, team, survey))
    assert resp.status_code == 200
    assert b'name="q_text"' in resp.content


# ---------------------------------------------------------------------------
# Team portal: POST answer validation
# ---------------------------------------------------------------------------


def test_post_rejects_missing_required_answer(client):
    tournament, _league, team, survey, contact = setup_survey(INPUT_QUESTION)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {})
    assert resp.status_code == 400
    assert b"This field is required" in resp.content
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert "q_text" not in answer.answers
    assert answer.submitted_at is None


def test_post_rejects_scale_out_of_range(client):
    tournament, _league, team, survey, contact = setup_survey(SCALE_QUESTION)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {"q_scale": "99"})
    assert resp.status_code == 400
    assert b"between 1 and 5" in resp.content


def test_post_accepts_scale_in_range(client):
    tournament, _league, team, survey, contact = setup_survey(SCALE_QUESTION)
    client.force_login(contact)

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"q_scale": "3"},
        follow=True,
    )
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_scale"] == 3


def test_post_rejects_select_invalid_option(client):
    tournament, _league, team, survey, contact = setup_survey(SELECT_QUESTION)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {"q_select": "bogus"})
    assert resp.status_code == 400
    assert b"Select a valid option" in resp.content


def test_post_accepts_valid_select_option(client):
    tournament, _league, team, survey, contact = setup_survey(SELECT_QUESTION)
    client.force_login(contact)

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"q_select": "junior"},
        follow=True,
    )
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_select"] == "junior"


def test_explanation_only_question_needs_no_answer(client):
    tournament, _league, team, survey, contact = setup_survey(EXPLANATION_QUESTION)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {}, follow=True)
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.fixed is True


# ---------------------------------------------------------------------------
# Team portal: teamVote
# ---------------------------------------------------------------------------


def test_teamvote_stores_real_pk_not_display_string(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=league, name="Other FC")
    survey = SurveyFactory(tournament=tournament, questions=[TEAMVOTE_QUESTION])
    contact = team_contact(team)
    client.force_login(contact)

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"q_vote": str(other_team.pk)},
        follow=True,
    )
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_vote"] == str(other_team.pk)
    assert answer.answers["q_vote"] != other_team.name


def test_teamvote_cannot_vote_for_self(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    survey = SurveyFactory(tournament=tournament, questions=[TEAMVOTE_QUESTION])
    contact = team_contact(team)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {"q_vote": str(team.pk)})
    assert resp.status_code == 400
    assert b"Select a valid team" in resp.content


def test_teamvote_restricted_to_teamvote_leagues_when_set(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    other_league = make_rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    in_scope_team = TeamFactory(league=league, name="In Scope")
    out_of_scope_team = TeamFactory(league=other_league, name="Out Of Scope")
    question = {**TEAMVOTE_QUESTION, "teamvote_leagues": [league.pk]}
    survey = SurveyFactory(tournament=tournament, questions=[question])
    contact = team_contact(team)
    client.force_login(contact)

    ok = client.post(
        team_survey_url(tournament, team, survey),
        {"q_vote": str(in_scope_team.pk)},
        follow=True,
    )
    assert ok.status_code == 200

    SurveyAnswer.objects.filter(survey=survey, team=team).delete()
    rejected = client.post(
        team_survey_url(tournament, team, survey),
        {"q_vote": str(out_of_scope_team.pk)},
    )
    assert rejected.status_code == 400


def test_teamvote_unset_leagues_offers_whole_tournament():
    """Plan doc's teamVote description: an unset teamvote_leagues offers
    every team in the tournament, not zero teams (the source's Angular
    `.includes()` footgun) and not just the team's own league."""
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    other_league = make_rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    own_league_team = TeamFactory(league=league)
    other_league_team = TeamFactory(league=other_league)
    survey = SurveyFactory(tournament=tournament, questions=[TEAMVOTE_QUESTION])

    from documents.surveys import _teamvote_candidates

    candidates = _teamvote_candidates(survey, TEAMVOTE_QUESTION, team)
    assert own_league_team in candidates
    assert other_league_team in candidates
    assert team not in candidates


# ---------------------------------------------------------------------------
# Team portal: file uploads (draft, never finalizes)
# ---------------------------------------------------------------------------


class _FormOwnership(HTMLParser):
    """Minimal HTML form-owner model: records whether any ``<form>`` opens
    inside another (browsers drop the nested start tag and let its
    ``</form>`` close the OUTER form) and which form owns each control --
    the ``form="id"`` attribute if present, else the enclosing form."""

    CONTROLS = {"input", "button", "select", "textarea"}

    def __init__(self):
        super().__init__()
        self.forms = []
        self.controls = []
        self.nested = False
        self._open = []
        self._button = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.nested = self.nested or bool(self._open)
            self.forms.append(attrs)
            self._open.append(len(self.forms) - 1)
        elif tag in self.CONTROLS:
            control = {"tag": tag, "attrs": attrs, "text": "", "enclosing": None}
            if self._open:
                control["enclosing"] = self._open[-1]
            self.controls.append(control)
            if tag == "button":
                self._button = control

    def handle_endtag(self, tag):
        if tag == "form" and self._open:
            self._open.pop()
        elif tag == "button":
            self._button = None

    def handle_data(self, data):
        if self._button is not None:
            self._button["text"] += data.strip()

    def owner(self, control):
        form_id = control["attrs"].get("form")
        if form_id is None:
            return control["enclosing"]
        matches = [i for i, f in enumerate(self.forms) if f.get("id") == form_id]
        assert len(matches) == 1, f"form={form_id!r} must reference exactly one form"
        return matches[0]

    def owned_by(self, form_index):
        return [c for c in self.controls if self.owner(c) == form_index]


def test_portal_file_upload_forms_are_not_nested_in_main_form(client):
    """C3 regression: a nested upload <form> stole the main form's Submit
    button in real browsers. Each file question must have its own
    multipart form, and Submit must belong to the main answer form."""
    second_file = {**FILE_QUESTION, "question_id": "q_file2", "title": "Second"}
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"questions": [INPUT_QUESTION, FILE_QUESTION, second_file]}
    )
    client.force_login(contact)
    resp = client.get(team_survey_url(tournament, team, survey))
    parser = _FormOwnership()
    parser.feed(resp.content.decode())

    assert parser.nested is False
    by_name = {c["attrs"].get("name"): c for c in parser.controls}
    main = parser.owner(by_name["q_text"])
    submit = next(c for c in parser.controls if c["tag"] == "button" and c["text"] == "Submit")
    assert parser.owner(submit) == main
    assert not any(c["attrs"].get("name") == "upload_question_id" for c in parser.owned_by(main))

    file_inputs = [c for c in parser.controls if c["attrs"].get("type") == "file"]
    assert len(file_inputs) == 2
    for qid, file_input in zip(["q_file", "q_file2"], file_inputs, strict=True):
        upload_form = parser.owner(file_input)
        assert upload_form is not None and upload_form != main
        assert parser.forms[upload_form].get("enctype") == "multipart/form-data"
        owned = parser.owned_by(upload_form)
        hidden = [c["attrs"] for c in owned if c["attrs"].get("name") == "upload_question_id"]
        assert hidden == [{"type": "hidden", "name": "upload_question_id", "value": qid}]
        assert any(c["tag"] == "button" and c["text"] == "Upload" for c in owned)


def test_file_upload_for_64_char_question_id_fits_file_field(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    qid = "q" * 64
    tournament, _league, team, survey, contact = setup_survey({**FILE_QUESTION, "question_id": qid})
    client.force_login(contact)

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"upload_question_id": qid, "file": _upload(name="a-fairly-long-team-photo-name.jpg")},
    )

    assert resp.status_code == 302
    stored = SurveyFileAnswer.objects.get(question_id=qid)
    assert len(stored.file.name) <= SurveyFileAnswer._meta.get_field("file").max_length


def test_file_only_upload_does_not_set_fixed(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, _league, team, survey, contact = setup_survey(FILE_QUESTION)
    client.force_login(contact)

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"upload_question_id": "q_file", "file": _upload()},
        follow=True,
    )
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.fixed is False
    assert answer.submitted_at is None
    assert SurveyFileAnswer.objects.filter(answer=answer, question_id="q_file").exists()


def test_post_upload_rejects_oversized_file(client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(SurveyFileUploadForm, "MAX_FILE_BYTES", 5)
    tournament, _league, team, survey, contact = setup_survey(FILE_QUESTION)
    client.force_login(contact)

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"upload_question_id": "q_file", "file": _upload()},
    )
    assert resp.status_code == 400
    assert b"too large" in resp.content
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert not SurveyFileAnswer.objects.filter(answer=answer, question_id="q_file").exists()


def test_post_upload_required_missing_at_final_submit_is_rejected(client):
    tournament, _league, team, survey, contact = setup_survey(FILE_QUESTION)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {})
    assert resp.status_code == 400
    assert b"This file is required" in resp.content


def test_final_submit_succeeds_once_file_already_uploaded(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, _league, team, survey, contact = setup_survey(FILE_QUESTION)
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)
    client.post(url, {"upload_question_id": "q_file", "file": _upload()})

    resp = client.post(url, {}, follow=True)
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.fixed is True
    assert answer.submitted_at is not None


def test_post_replaces_existing_file_on_reupload(
    client, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    tournament, _league, team, survey, contact = setup_survey(FILE_QUESTION)
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)

    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {"upload_question_id": "q_file", "file": _upload(name="first.jpg")})
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    first_file = SurveyFileAnswer.objects.get(answer=answer, question_id="q_file")
    first_path = first_file.file.path
    assert pathlib.Path(first_path).exists()

    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {"upload_question_id": "q_file", "file": _upload(name="second.jpg")})

    assert SurveyFileAnswer.objects.filter(answer=answer, question_id="q_file").count() == 1
    second_file = SurveyFileAnswer.objects.get(answer=answer, question_id="q_file")
    assert second_file.original_name == "second.jpg"
    assert not pathlib.Path(first_path).exists()


# ---------------------------------------------------------------------------
# Team portal: resubmission lock (fixed / allow_reedit)
# ---------------------------------------------------------------------------


def test_second_submission_blocked_when_fixed_and_no_reedit(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"allow_reedit": False}
    )
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)
    client.post(url, {"q_text": "first answer"}, follow=True)

    resp = client.post(url, {"q_text": "second answer"})
    assert resp.status_code == 403
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_text"] == "first answer"


def test_submission_losing_the_race_does_not_overwrite_the_fixed_answer(client, monkeypatch):
    # A concurrent submit fixes the answer after this request's pre-check, before its write.
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"allow_reedit": False}
    )
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)
    real_validate = surveys._validate_answers

    def validate_then_lose_race(*args, **kwargs):
        result = real_validate(*args, **kwargs)
        with unlogged_writes("simulates the concurrent request that fixed the answer"):
            SurveyAnswer.objects.filter(survey=survey, team=team).update(
                answers={"q_text": "first answer"}, fixed=True
            )
        return result

    monkeypatch.setattr(surveys, "_validate_answers", validate_then_lose_race)
    resp = client.post(url, {"q_text": "second answer"})
    assert resp.status_code == 403
    assert SurveyAnswer.objects.get(survey=survey, team=team).answers["q_text"] == "first answer"


def test_get_is_read_only_after_fixed_lock(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"allow_reedit": False}
    )
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)
    client.post(url, {"q_text": "first answer"}, follow=True)

    resp = client.get(url)
    assert resp.status_code == 200
    assert b'name="q_text"' not in resp.content
    assert b"first answer" in resp.content


def test_second_submission_allowed_when_reedit_enabled(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"allow_reedit": True}
    )
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)
    client.post(url, {"q_text": "first answer"}, follow=True)

    resp = client.post(url, {"q_text": "second answer"}, follow=True)
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_text"] == "second answer"
    assert answer.fixed is False


def test_host_can_resubmit_past_the_lock(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"allow_reedit": False}
    )
    client.force_login(contact)
    url = team_survey_url(tournament, team, survey)
    client.post(url, {"q_text": "first answer"}, follow=True)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(url, {"q_text": "host override"}, follow=True)
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_text"] == "host override"


# ---------------------------------------------------------------------------
# Team portal: deadline enforcement
# ---------------------------------------------------------------------------


def test_post_past_deadline_rejected_for_team(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={
            "opens_at": timezone.now() - timedelta(days=2),
            "deadline": timezone.now() - timedelta(days=1),
        },
    )
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {"q_text": "short"})
    assert resp.status_code == 403
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers == {}


def test_post_past_deadline_allowed_for_host(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={
            "opens_at": timezone.now() - timedelta(days=2),
            "deadline": timezone.now() - timedelta(days=1),
        },
    )
    client.force_login(contact)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"q_text": "short"},
        follow=True,
    )
    assert resp.status_code == 200
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers["q_text"] == "short"


# ---------------------------------------------------------------------------
# Portal home card (conditional, multi-survey render)
# ---------------------------------------------------------------------------


def test_portal_home_hides_card_for_survey_not_yet_open(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={"name": "Future Survey", "opens_at": timezone.now() + timedelta(days=1)},
    )
    client.force_login(contact)

    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"Future Survey" in resp.content
    # Not-yet-open surveys render as plain text, not a clickable link.
    survey_url = team_survey_url(tournament, team, survey)
    assert survey_url.encode() not in resp.content


def test_portal_home_shows_open_survey_link_and_badge(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"name": "Kickoff Survey"}
    )
    client.force_login(contact)

    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"Kickoff Survey" in resp.content
    survey_url = team_survey_url(tournament, team, survey)
    assert survey_url.encode() in resp.content
    assert b"Open" in resp.content


def test_portal_home_shows_answered_badge_after_submission(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"name": "Kickoff Survey"}
    )
    client.force_login(contact)
    client.post(team_survey_url(tournament, team, survey), {"q_text": "done"})

    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"Answered" in resp.content


def test_portal_home_shows_tournament_wide_survey_with_both_targets_empty(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    SurveyFactory(tournament=tournament, name="Everyone Survey", questions=[])
    contact = team_contact(team)
    client.force_login(contact)

    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"Everyone Survey" in resp.content


def test_portal_home_hides_survey_from_other_tournament(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    other_tournament = TournamentFactory()
    SurveyFactory(tournament=other_tournament, name="Not Mine", questions=[])
    contact = team_contact(team)
    client.force_login(contact)

    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"Not Mine" not in resp.content


def test_portal_home_hides_disabled_survey(client):
    tournament, _league, team, _survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"name": "Off Survey", "enabled": False}
    )
    client.force_login(contact)

    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"Off Survey" not in resp.content


def test_portal_home_shows_multiple_surveys(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    SurveyFactory(tournament=tournament, name="First Survey", questions=[])
    SurveyFactory(tournament=tournament, name="Second Survey", questions=[])
    client.force_login(team_contact(team))
    resp = client.get(portal_home_url(tournament, team))
    assert resp.status_code == 200
    assert b"First Survey" in resp.content
    assert b"Second Survey" in resp.content


# ---------------------------------------------------------------------------
# Model-layer: SurveyFileAnswer cleanup
# ---------------------------------------------------------------------------


def test_deleting_answer_deletes_file_from_storage(
    settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    survey = SurveyFactory(questions=[FILE_QUESTION])
    answer = SurveyAnswerFactory(survey=survey)
    file_answer = SurveyFileAnswerFactory(answer=answer, question_id="q_file")
    file_path = file_answer.file.path
    assert pathlib.Path(file_path).exists()

    with django_capture_on_commit_callbacks(execute=True):
        answer.delete()

    assert not pathlib.Path(file_path).exists()


# ---------------------------------------------------------------------------
# Rejected submission keeps the posted answers (RAV-RUN3-R1-F012)
# ---------------------------------------------------------------------------


def test_rejected_post_rerenders_posted_answers_not_saved_ones(client):
    tournament, _league, team, survey, contact = setup_survey(INPUT_QUESTION)
    client.force_login(contact)
    survey.questions = [
        copy.deepcopy(INPUT_QUESTION),
        copy.deepcopy(SELECT_QUESTION),
        copy.deepcopy(SCALE_QUESTION),
    ]
    survey.save()
    SurveyAnswerFactory(survey=survey, team=team, answers={"q_text": "old saved text"})

    resp = client.post(
        team_survey_url(tournament, team, survey),
        # q_select blank -> 400; q_scale out of range is also rejected.
        {"q_text": "A long <b>answer</b>", "q_scale": "99"},
    )

    assert resp.status_code == 400
    body = resp.content.decode()
    assert "A long &lt;b&gt;answer&lt;/b&gt;" in body  # autoescaped, not raw HTML
    assert "old saved text" not in body
    assert 'value="99"' in body
    answer = SurveyAnswer.objects.get(survey=survey, team=team)
    assert answer.answers == {"q_text": "old saved text"}
    assert answer.submitted_at is None


def test_rejected_post_drops_invalid_team_vote_but_keeps_text(client):
    tournament, _league, team, survey, contact = setup_survey(INPUT_QUESTION)
    client.force_login(contact)
    survey.questions = [copy.deepcopy(INPUT_QUESTION), copy.deepcopy(TEAMVOTE_QUESTION)]
    survey.save()

    resp = client.post(
        team_survey_url(tournament, team, survey),
        {"q_text": "kept text", "q_vote": str(team.pk)},  # own team is not a candidate
    )

    assert resp.status_code == 400
    assert b"Select a valid team" in resp.content
    assert b"kept text" in resp.content


def test_a_non_numeric_team_vote_is_a_form_error_not_a_crash(client):
    tournament, _league, team, survey, contact = setup_survey(TEAMVOTE_QUESTION)
    client.force_login(contact)

    resp = client.post(team_survey_url(tournament, team, survey), {"q_vote": "abc"})

    assert resp.status_code == 400
    assert b"Select a valid team" in resp.content


# ---------------------------------------------------------------------------
# Survey windows are entered and shown in the tournament timezone
# (RAV-RUN3-R1-F009)
# ---------------------------------------------------------------------------


def test_builder_window_round_trips_in_tournament_timezone(client):
    tournament = TournamentFactory(is_public=False, timezone="Asia/Tokyo")
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": survey.name,
            "enabled": "on",
            "opens_at": "2026-07-01T09:00",
            "deadline": "2026-07-01T23:59",
            "questions_json": "[]",
        },
    )
    assert resp.status_code in (302, 303)
    survey.refresh_from_db()
    assert survey.opens_at == datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    assert survey.deadline == datetime(2026, 7, 1, 14, 59, tzinfo=UTC)

    body = client.get(_edit_url(tournament, survey)).content.decode()
    assert 'value="2026-07-01T09:00"' in body
    assert 'value="2026-07-01T23:59"' in body
    assert "Time zone: Asia/Tokyo." in body

    body = client.get(_list_url(tournament)).content.decode()
    assert "Deadline (Asia/Tokyo)" in body
    assert "2026-07-01 23:59" in body


def test_portal_shows_survey_times_in_tournament_timezone_with_label(client):
    tournament, _league, team, survey, contact = setup_survey(
        INPUT_QUESTION, survey_kwargs={"deadline": datetime(2099, 7, 1, 14, 59, tzinfo=UTC)}
    )
    client.force_login(contact)
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])

    home = client.get(portal_home_url(tournament, team))
    assert b"Deadline 2099-07-01 23:59 (Asia/Tokyo)." in home.content
    page = client.get(team_survey_url(tournament, team, survey))
    assert b"Deadline: 2099-07-01 23:59 (Asia/Tokyo)" in page.content


# ---------------------------------------------------------------------------
# Host: the shared visual builder (U015)
# ---------------------------------------------------------------------------


def _builder_page(client, tournament, survey):
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    resp = client.get(_edit_url(tournament, survey))
    assert resp.status_code == 200
    return resp.content.decode()


def test_survey_editor_uses_the_hand_in_form_builder(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament, questions=_full_questions())
    html = _builder_page(client, tournament, survey)
    assert "data-block-builder" in html and "data-flat" in html
    assert "raw JSON, not a drag-and-drop" not in html
    # Survey kinds only: no per-format uploads or links; the vote type is offered.
    assert 'value="teamVote"' in html and 'value="picture"' not in html
    # The stored flat list seeds the builder unchanged.
    seeded = html.split('id="blocks-data" type="application/json">')[1].split("</script>")[0]
    assert json.loads(seeded) == survey.questions


def test_survey_editor_saves_what_the_builder_posts_in_the_stored_format(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    posted = [
        {
            "question_id": "r1",
            "type": "scale",
            "title": "Rate us",
            "scale": {"least": 1, "most": 6},
        },
        {"question_id": "v1", "type": "teamVote", "title": "Best", "teamvote_leagues": [league.pk]},
        {"question_id": "t1", "type": "input", "title": "Why?", "description": "Short"},
    ]
    resp = client.post(
        _edit_url(tournament, survey),
        {
            "name": "S",
            "opens_at": "2026-01-01T00:00",
            "deadline": "2026-02-01T00:00",
            "questions_editor": "visual",
            "questions_json": json.dumps(posted),
        },
    )
    assert resp.status_code == 302
    survey.refresh_from_db()
    assert survey.questions == posted


def test_failed_visual_save_reseeds_the_builder_and_raw_save_reopens_the_json(client):
    tournament = TournamentFactory(is_public=False)
    survey = SurveyFactory(tournament=tournament, questions=[])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    bad_scale = [
        {"question_id": "r", "type": "scale", "title": "R", "scale": {"least": 5, "most": 1}}
    ]
    base = {"name": "S", "opens_at": "2026-01-01T00:00", "deadline": "2026-02-01T00:00"}
    resp = client.post(
        _edit_url(tournament, survey),
        {**base, "questions_editor": "visual", "questions_json": json.dumps(bad_scale)},
    )
    html = resp.content.decode()
    assert resp.status_code == 400 and "data-start-json" not in html
    seeded = html.split('id="blocks-data" type="application/json">')[1].split("</script>")[0]
    assert json.loads(seeded) == bad_scale  # the unsaved edit seeds the builder
    raw = client.post(
        _edit_url(tournament, survey),
        {**base, "questions_editor": "json", "questions_json": json.dumps(bad_scale)},
    )
    assert "data-start-json" in raw.content.decode()


def test_deleting_an_answer_with_a_non_numeric_team_is_a_404(client):
    tournament, _league, _team, survey, _contact = setup_survey(INPUT_QUESTION)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_answers_url(tournament, survey), {"delete_team_pk": "abc"})

    assert resp.status_code == 404
