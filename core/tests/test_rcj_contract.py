"""The server side of the command contract (FRONTEND-ARCHITECTURE 1.3): a stub view answers the four shapes."""

import json

import pytest
from django.http import JsonResponse
from django.test import Client, override_settings
from django.urls import path
from django.views import View


class RcjStubCommandView(View):
    """Stub command view answering the four shapes of FRONTEND-ARCHITECTURE 1.3."""

    http_method_names = ["post"]

    def post(self, request):
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._answer(
                {"error": "Send a JSON object.", "errors": ["Send a JSON object."]}, 400
            )
        mode = body.get("mode", "ok")
        if mode == "confirm" and not body.get("confirm"):
            warnings = [
                {"kind": "overlap", "level": "amber", "text": "It overlaps Lunch."},
                {"kind": "table-closed", "level": "red", "text": "The field is closed then."},
            ]
            return self._answer(
                {
                    "needs_confirm": True,
                    "warnings": warnings,
                    "token": "t1",
                    "kinds": ["overlap", "table-closed"],
                },
                409,
            )
        if mode == "stale" or (body.get("token") not in (None, "current")):
            return self._answer(
                {
                    "stale": True,
                    "message": "Poster was changed by Anna 2 minutes ago. Nothing was saved.",
                    "state": {"token": "current"},
                },
                409,
            )
        if mode == "error":
            return self._answer(
                {
                    "error": "That field does not take the league.",
                    "errors": ["That field does not take the league."],
                },
                400,
            )
        if mode == "forbidden":
            return self._answer({"error": "You may not do that."}, 403)
        if mode == "archived":
            return self._answer({"ok": False, "reason": "archived"}, 423)
        return self._answer(
            {
                "ok": True,
                "message": "Done.",
                "state": {"token": "current", "echo": body.get("value")},
            },
            200,
        )

    @staticmethod
    def _answer(payload, status):
        response = JsonResponse(payload, status=status)
        response["Cache-Control"] = "no-store"
        return response


urlpatterns = [path("stub/", RcjStubCommandView.as_view())]
URL = "/stub/"


@pytest.fixture
def post():
    client = Client()

    def go(**body):
        return client.post(URL, data=body, content_type="application/json")

    with override_settings(ROOT_URLCONF=__name__):
        yield go


def test_needs_confirm_first_and_ok_once_confirmed(post):
    first = post(mode="confirm")
    assert first.status_code == 409
    body = first.json()
    assert body["needs_confirm"] is True and body["token"] == "t1"
    assert [w["level"] for w in body["warnings"]] == ["amber", "red"]
    again = post(mode="confirm", confirm={"kinds": body["kinds"], "token": body["token"]})
    assert again.status_code == 200 and again.json()["ok"] is True


def test_stale_when_the_token_is_old_and_nothing_is_saved(post):
    r = post(mode="ok", token="old", value=1)
    assert r.status_code == 409
    assert r.json()["stale"] is True and "Nothing was saved" in r.json()["message"]
    assert r.json()["state"] == {"token": "current"}


@pytest.mark.parametrize("mode,status", [("error", 400), ("forbidden", 403)])
def test_errors_are_400_and_403_with_a_message(post, mode, status):
    r = post(mode=mode)
    assert r.status_code == status and r.json()["error"]


def test_archived_is_423(post):
    r = post(mode="archived")
    assert r.status_code == 423 and r.json() == {"ok": False, "reason": "archived"}


def test_a_body_that_is_not_an_object_is_a_400(post):
    r = Client().post(URL, data="[1]", content_type="application/json")
    assert r.status_code == 400
