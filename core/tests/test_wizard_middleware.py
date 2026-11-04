"""The wizard's background save is answered with a verdict, not a followed redirect (V5-7)."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

WIZARD = {"HTTP_X_REQUESTED_WITH": "wizard"}


def _url(tournament):
    return reverse("tournament:notification_reminders", kwargs={"slug": tournament.slug})


def test_a_saved_form_answers_saved(host_client, tournament):
    response = host_client.post(
        _url(tournament),
        {"offsets_match__value": ["20"], "offsets_match__unit": ["minutes"]},
        **WIZARD,
    )
    assert response.status_code == 204
    assert response["X-Wizard-Saved"] == "1"


def test_a_refused_save_answers_not_saved_with_the_page_that_shows_why(host_client, tournament):
    response = host_client.post(
        _url(tournament),
        {"offsets_match__value": ["soon"], "offsets_match__unit": ["minutes"]},
        **WIZARD,
    )
    assert response["X-Wizard-Saved"] == "0"
    assert response["X-Wizard-Location"]


def test_a_session_timeout_is_not_a_saved_page():
    from django.http import HttpResponseRedirect
    from django.test import RequestFactory

    from core.wizard_middleware import WizardSaveMiddleware

    login = reverse("accounts:login")
    middleware = WizardSaveMiddleware(lambda request: HttpResponseRedirect(f"{login}?next=/x/"))
    response = middleware(RequestFactory().post("/x/", **WIZARD))
    assert response["X-Wizard-Saved"] == "0"
    assert response["X-Wizard-Location"].startswith(login)


def test_an_ordinary_post_still_redirects(host_client, tournament):
    response = host_client.post(
        _url(tournament), {"offsets_match__value": ["20"], "offsets_match__unit": ["minutes"]}
    )
    assert response.status_code == 302
