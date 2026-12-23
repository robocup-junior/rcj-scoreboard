"""The wizard's background save is answered with a verdict, not a followed redirect (V5-7)."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

WIZARD = {"HTTP_X_REQUESTED_WITH": "wizard"}


def _url(tournament):
    return reverse("tournament:notification_reminders", kwargs={"slug": tournament.slug})


@pytest.mark.sweep
def test_the_background_save_is_answered_with_a_verdict_and_an_ordinary_post_redirects(
    host_client, tournament
):
    saved = {"offsets_match__value": ["20"], "offsets_match__unit": ["minutes"]}
    response = host_client.post(_url(tournament), saved, **WIZARD)
    assert response.status_code == 204
    assert response["X-Wizard-Saved"] == "1"
    # A refused save answers not saved, with the page that shows why.
    refused = {"offsets_match__value": ["soon"], "offsets_match__unit": ["minutes"]}
    response = host_client.post(_url(tournament), refused, **WIZARD)
    assert response["X-Wizard-Saved"] == "0"
    assert response["X-Wizard-Location"]
    assert host_client.post(_url(tournament), saved).status_code == 302


def test_a_session_timeout_is_not_a_saved_page():
    from django.http import HttpResponseRedirect
    from django.test import RequestFactory

    from core.setup.middleware import WizardSaveMiddleware

    login = reverse("accounts:login")
    middleware = WizardSaveMiddleware(lambda request: HttpResponseRedirect(f"{login}?next=/x/"))
    response = middleware(RequestFactory().post("/x/", **WIZARD))
    assert response["X-Wizard-Saved"] == "0"
    assert response["X-Wizard-Location"].startswith(login)
