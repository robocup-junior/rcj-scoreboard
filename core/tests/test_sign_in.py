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


def test_a_signed_out_caller_gets_the_sign_in_page_or_a_401():
    """One private and one public tournament serve every case: the tournament rows are why this
    takes over 0.5 s."""
    private = TournamentFactory(is_public=False, slug="secret-open")
    public = TournamentFactory(is_public=True)

    # A page that needs an account sends the caller to sign in and back.
    for tournament, path in (
        (private, ""),  # a private tournament's dashboard
        (private, "calendar/"),
        (public, "calendar/"),  # staff only
        (public, "referees/"),  # linked people only (not in PUBLIC_PAGES)
    ):
        url = f"/t/{tournament.slug}/{path}?view=week"
        response = _client().get(url)
        assert response.status_code == 302, (tournament.slug, path)
        assert response["Location"] == f"{LOGIN}/t/{tournament.slug}/{path}%3Fview%3Dweek"

    # A private slug answers like an unknown one.
    client = _client()
    for path in ("", "calendar/", "calendar/data/"):
        known = client.get(f"/t/{private.slug}/{path}")
        unknown = client.get(f"/t/no-such-open/{path}")
        assert known.status_code == unknown.status_code == 302, path
        assert known["Location"] == unknown["Location"].replace("no-such-open", "secret-open")

    # A signed-out fetch gets 401 JSON, for a known and an unknown slug alike.
    for slug in (private.slug, public.slug, "no-such-open"):
        response = _client().get(
            f"/t/{slug}/calendar/data/", headers={"Accept": "application/json"}
        )
        assert response.status_code == 401, slug
        assert response.json() == {
            "ok": False,
            "reason": "signed_out",
            "error": "You are signed out. Sign in again; nothing was changed.",
            "login_url": "/accounts/login/",
        }

    # A public page still opens signed out; a signed-in fetch without access keeps its 403.
    response = _client().get(f"/t/{public.slug}/")
    assert response.status_code == 200
    assert public.name in response.content.decode()
    viewer = make_caller("viewer", public)
    response = _client(viewer).get(
        f"/t/{public.slug}/calendar/data/", headers={"Accept": "application/json"}
    )
    assert response.status_code == 403
