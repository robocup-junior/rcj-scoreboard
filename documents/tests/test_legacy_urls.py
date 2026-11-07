"""Old team-facing paths (emailed links, rich-text image URLs) 308 to the new ones, token kept."""

import io

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from documents.hub import ensure_soccer_materials
from documents.models import Document, SubmissionImage
from documents.portal import get_or_create_team_profile
from documents.tests.factories import (
    CabinetFileFactory,
    DocumentFactory,
    SubmissionFactory,
    SurveyFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def rescue_team():
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RSC")
    DocumentFactory(league=league, enabled=True, blocks=[])
    team = TeamFactory(league=league)
    return team, get_or_create_team_profile(team).access_token


def _base(team):
    return f"/t/{team.league.tournament.slug}"


def _assert_308(response, new_path):
    assert response.status_code == 308
    assert response["Location"] == new_path


def test_old_portal_document_link_redirects_with_token(client, rescue_team):
    team, token = rescue_team
    base = _base(team)
    old = f"{base}/rescue/team/{team.pk}/{token}/document/"
    new = f"{base}/team/{team.pk}/{token}/document/"

    _assert_308(client.get(old), new)
    assert client.get(old, follow=True).status_code == 200


def test_old_portal_home_redirects_with_token(client, rescue_team):
    team, token = rescue_team
    base = _base(team)
    old = f"{base}/rescue/team/{team.pk}/{token}/"

    _assert_308(client.get(old), f"{base}/team/{team.pk}/{token}/")
    assert client.get(old, follow=True).status_code == 200


def test_old_portal_cabinet_and_file_redirect(client, rescue_team):
    team, token = rescue_team
    base = _base(team)
    cabinet_file = CabinetFileFactory(tournament=team.league.tournament, team=team)

    old = f"{base}/rescue/team/{team.pk}/{token}/cabinet/"
    _assert_308(client.get(old), f"{base}/team/{team.pk}/{token}/cabinet/")
    assert client.get(old, follow=True).status_code == 200

    old = f"{base}/rescue/team/{team.pk}/{token}/cabinet/files/{cabinet_file.pk}/"
    _assert_308(client.get(old), f"{base}/team/{team.pk}/{token}/cabinet/files/{cabinet_file.pk}/")
    response = client.get(old, follow=True)
    assert response.status_code == 200
    response.close()


def test_old_portal_survey_link_redirects(client, rescue_team):
    team, token = rescue_team
    base = _base(team)
    survey = SurveyFactory(tournament=team.league.tournament)

    old = f"{base}/rescue/team/{team.pk}/{token}/survey/{survey.pk}/"
    _assert_308(client.get(old), f"{base}/team/{team.pk}/{token}/survey/{survey.pk}/")
    assert client.get(old, follow=True).status_code == 200


def test_old_soccer_material_links_redirect(client):
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SOC")
    ensure_soccer_materials(league)
    team = TeamFactory(league=league)
    token = get_or_create_team_profile(team).access_token
    item = Document.objects.filter(league=league, kind=Document.Kind.ITEM).first()
    base = _base(team)

    old = f"{base}/team/{team.pk}/{token}/materials/{item.pk}/"
    _assert_308(client.get(old), f"{base}/team/{team.pk}/{token}/documents/{item.pk}/")
    assert client.get(old, follow=True).status_code == 200

    old = f"{base}/team/{team.pk}/{token}/materials/{item.pk}/upload-image/"
    _assert_308(client.get(old), f"{base}/team/{team.pk}/{token}/documents/{item.pk}/upload-image/")


def test_redirect_keeps_query_string_and_method(client, rescue_team):
    team, token = rescue_team
    base = _base(team)
    old = f"{base}/rescue/team/{team.pk}/{token}/document/"

    _assert_308(client.get(old + "?x=1&y=2"), f"{base}/team/{team.pk}/{token}/document/?x=1&y=2")
    _assert_308(client.post(old, {"a": "b"}), f"{base}/team/{team.pk}/{token}/document/")


def test_old_answer_image_url_still_serves(client, rescue_team):
    team, _token = rescue_team
    base = _base(team)
    submission = SubmissionFactory(
        portal=get_or_create_team_profile(team),
        document=Document.objects.get(league=team.league),
    )
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
    image = SubmissionImage.objects.create(
        submission=submission, question_id="q", file=ContentFile(buf.getvalue(), name="a.png")
    )

    old = f"{base}/rescue/document-images/{image.access_key}/"
    _assert_308(client.get(old), f"{base}/documents/images/{image.access_key}/")
    response = client.get(old, follow=True)
    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    response.close()


@pytest.mark.parametrize(
    ("old", "name", "kwargs"),
    [
        ("rescue/cabinet/", "cabinet:browse", {}),
        ("rescue/cabinet/league/RSC/", "cabinet:league", {"abbrev": "RSC"}),
        ("rescue/surveys/", "surveys:list", {}),
        ("rescue/surveys/3/edit/", "surveys:edit", {"pk": 3}),
        ("rescue/my-reviews/", "documents:my_reviews", {}),
        ("rescue/document-admin/", "documents:rescue_hub", {}),
        ("rescue/document-config/teams/", "documents:teams", {}),
        ("leagues/RSC/rescue/document-config/", "documents:settings", {"abbrev": "RSC"}),
        (
            "leagues/RSC/rescue/document-config/review/4/",
            "documents:review_team",
            {"abbrev": "RSC", "team_pk": 4},
        ),
    ],
)
def test_old_staff_paths_on_main_redirect(client, old, name, kwargs):
    new = reverse(name, kwargs={"slug": "cup", **kwargs})
    _assert_308(client.get(f"/t/cup/{old}"), new)
