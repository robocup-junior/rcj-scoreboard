"""The wizard's background save is answered with a verdict, not a followed redirect (V5-7)."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

WIZARD = {"HTTP_X_REQUESTED_WITH": "wizard"}


def test_a_session_timeout_is_not_a_saved_page():
    from django.http import HttpResponseRedirect
    from django.test import RequestFactory

    from core.setup.middleware import WizardSaveMiddleware

    login = reverse("accounts:login")
    middleware = WizardSaveMiddleware(lambda request: HttpResponseRedirect(f"{login}?next=/x/"))
    response = middleware(RequestFactory().post("/x/", **WIZARD))
    assert response["X-Wizard-Saved"] == "0"
    assert response["X-Wizard-Location"].startswith(login)
