"""A signed-out caller on a page that needs an account gets the sign-in page, not a 404 (#570)."""

import pytest
from django.test import Client

from core.tests.factories import TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

LOGIN = "/accounts/login/?next="


def _client(user=None) -> Client:
    client = Client()
    if user is not None:
        client.force_login(user)
    return client


@pytest.mark.parametrize(
    "public, path",
    [
        (False, ""),  # a private tournament's dashboard
        (False, "calendar/"),
        (False, "fields/"),
        (True, "calendar/"),  # staff only
        (True, "referees/"),  # linked people only (not in PUBLIC_PAGES)
    ],
)
def test_signed_out_page_redirects_to_sign_in_and_back(public, path):
    tournament = TournamentFactory(is_public=public)
    url = f"/t/{tournament.slug}/{path}?view=week"
    response = _client().get(url)
    assert response.status_code == 302
    assert response["Location"] == f"{LOGIN}/t/{tournament.slug}/{path}%3Fview%3Dweek"


def test_private_slug_answers_a_signed_out_caller_like_an_unknown_one():
    private = TournamentFactory(is_public=False, slug="secret-open")
    client = _client()
    for path in ("", "calendar/", "calendar/data/"):
        known = client.get(f"/t/{private.slug}/{path}")
        unknown = client.get(f"/t/no-such-open/{path}")
        assert known.status_code == unknown.status_code == 302
        assert known["Location"] == unknown["Location"].replace("no-such-open", "secret-open")


@pytest.mark.parametrize("public", [False, True])
def test_signed_out_fetch_gets_401_json(public):
    tournament = TournamentFactory(is_public=public)
    for slug in (tournament.slug, "no-such-open"):
        response = _client().get(
            f"/t/{slug}/calendar/data/", headers={"Accept": "application/json"}
        )
        assert response.status_code == 401
        assert response.json() == {
            "ok": False,
            "reason": "signed_out",
            "error": "You are signed out. Sign in again; nothing was changed.",
            "login_url": "/accounts/login/",
        }


def test_public_page_still_opens_signed_out():
    tournament = TournamentFactory(is_public=True)
    response = _client().get(f"/t/{tournament.slug}/")
    assert response.status_code == 200
    assert tournament.name in response.content.decode()


@pytest.mark.parametrize(
    "public, path, status",
    [
        (False, "", 404),  # a private tournament stays hidden
        (False, "calendar/", 404),
        (True, "calendar/", 403),  # staff only
        (True, "referees/", 404),  # linked people only
    ],
)
def test_signed_in_caller_without_access_keeps_404_or_403(public, path, status):
    tournament = TournamentFactory(is_public=public)
    viewer = make_caller("viewer", tournament)
    assert _client(viewer).get(f"/t/{tournament.slug}/{path}").status_code == status
    assert _client(viewer).get("/t/no-such-open/").status_code == 404


def test_signed_in_fetch_without_access_keeps_403():
    tournament = TournamentFactory(is_public=True)
    viewer = make_caller("viewer", tournament)
    response = _client(viewer).get(
        f"/t/{tournament.slug}/calendar/data/", headers={"Accept": "application/json"}
    )
    assert response.status_code == 403
