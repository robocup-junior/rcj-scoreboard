"""Old team-facing paths (emailed links, rich-text image URLs) 308 to the new ones, token kept."""

import io

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from documents.models import Document, SubmissionImage
from documents.tests.factories import (
    CabinetFileFactory,
    DocumentFactory,
    SubmissionFactory,
    SurveyFactory,
    rescue_document_pk,
    seed_standard,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def rescue_team():
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RSC")
    DocumentFactory(league=league, enabled=True, blocks=[])
    team = TeamFactory(league=league)
    return team, team.portal.access_token


def _base(team):
    return f"/t/{team.league.tournament.slug}"


def _assert_308(response, new_path):
    assert response.status_code == 308
    assert response["Location"] == new_path


def test_old_portal_document_link_redirects_with_token(client, rescue_team):
    team, token = rescue_team
    base = _base(team)
    old = f"{base}/rescue/team/{team.pk}/{token}/document/"
    new = f"{base}/team/{team.pk}/{token}/documents/{rescue_document_pk(team.league)}/"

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
    seed_standard(league)
    team = TeamFactory(league=league)
    token = team.portal.access_token
    item = Document.objects.filter(league=league).first()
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
    new = f"{base}/team/{team.pk}/{token}/documents/{rescue_document_pk(team.league)}/"

    _assert_308(client.get(old + "?x=1&y=2"), f"{new}?x=1&y=2")
    _assert_308(client.post(old, {"a": "b"}), new)


def test_old_answer_image_url_still_serves(client, rescue_team):
    team, _token = rescue_team
    base = _base(team)
    submission = SubmissionFactory(
        portal=team.portal,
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
    ],
)
def test_old_staff_paths_on_main_redirect(client, old, name, kwargs):
    new = reverse(name, kwargs={"slug": "cup", **kwargs})
    _assert_308(client.get(f"/t/cup/{old}"), new)


def test_old_rescue_hub_path_is_the_hub_on_rescue(client):
    new = reverse("documents:hub", kwargs={"slug": "cup"}) + "?sport=rescue"
    _assert_308(client.get("/t/cup/rescue/document-admin/"), new)


def test_old_rescue_document_config_paths_go_to_the_leagues_first_document(client, rescue_team):
    team, _token = rescue_team
    base = _base(team)
    pk = rescue_document_pk(team.league)
    old = f"{base}/leagues/RSC/rescue/document-config/"
    _assert_308(client.get(old), f"{base}/leagues/RSC/documents/{pk}/")
    _assert_308(
        client.get(f"{old}review/{team.pk}/"),
        f"{base}/leagues/RSC/documents/{pk}/review/{team.pk}/",
    )


def test_old_rescue_hub_path_merges_its_query_with_the_sport(client):
    new = reverse("documents:hub", kwargs={"slug": "cup"})
    response = client.get("/t/cup/rescue/document-admin/?league=RSC")
    assert response.status_code == 308
    assert response["Location"] in (f"{new}?league=RSC&sport=rescue",)
