"""The server side of the command contract (FRONTEND-ARCHITECTURE 1.3): a stub view answers the four shapes."""

import pytest
from django.test import Client, override_settings
from django.urls import path

from core.views.rcj_stub import RcjStubCommandView

urlpatterns = [path("stub/", RcjStubCommandView.as_view())]
URL = "/stub/"


@pytest.fixture
def post():
    client = Client()

    def go(**body):
        return client.post(URL, data=body, content_type="application/json")

    with override_settings(ROOT_URLCONF=__name__):
        yield go


@pytest.mark.sweep
def test_ok_carries_message_and_state(post):
    r = post(mode="ok", value=7)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "message": "Done.", "state": {"token": "current", "echo": 7}}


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
