"""The RefMate app's endpoints under ``/api/v1/app/`` (#746)."""

import datetime as dt
import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import site_entries
from core.app_api import devices
from core.app_api.calendar import _tournaments
from core.models import AppDevice, OutboundEmail, SiteSettings, TeamContact, TeamEvent
from core.tests.factories import PersonFactory, StageFactory
from core.tests.notification_planner_helpers import raw
from core.tests.push_phone import Phone
from rescue.models import RescueRun
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    report_match,
)

pytestmark = pytest.mark.django_db

API = "/api/v1/app/"


def register(client, status=201, **body):
    body = {"platform": "android", "app_version": "0.10.6", **body}
    response = client.post(f"{API}devices/", body, content_type="application/json")
    assert response.status_code == status, response.content
    return response.json().get("device_token")


def as_device(secret, method="get", path="calendar/", body=None):
    """A call of the app itself: no cookies, and CSRF checks on as in production."""
    call = getattr(Client(enforce_csrf_checks=True), method)
    kwargs = {} if body is None else {"data": body, "content_type": "application/json"}
    return call(f"{API}{path}", headers={"Authorization": f"Bearer {secret}"}, **kwargs)


def set_push(secret, token, status=204):
    assert as_device(secret, "patch", "device/", {"push_token": token}).status_code == status


def the_device(secret):
    return AppDevice.objects.get(token_hash=devices._hash(secret))


def sign_out_url(secret):
    return reverse("core:profile_device_sign_out", args=[the_device(secret).pk])


def test_the_session_says_who_is_signed_in_and_lists_complete_platforms_only(client, user):
    site = SiteSettings(
        push_project_id="p",
        push_sender_id="1",
        push_android_api_key="k",
        push_android_app_id="a",
        push_ios_api_key="k",
        push_ios_app_id="i",
    )
    site.save()
    assert client.get(f"{API}session/").json()["push"] is None  # nothing can be sent without a key
    site.push_service_account = "a key"
    site.save()
    response = client.get(f"{API}session/")
    body = response.json()
    assert "no-store" in response["Cache-Control"]
    assert (body["signed_in"], body["user_key"]) == (False, None) and body["csrf_token"]
    assert body["push"] == {
        "android": {"api_key": "k", "app_id": "a", "project_id": "p", "sender_id": "1"}
    }

    site.push_android_api_key = ""
    site.save()
    keys = set()
    for _ in range(2):
        again = Client()
        again.force_login(user)
        body = again.get(f"{API}session/").json()
        assert body["signed_in"] and body["push"] is None
        keys.add(body["user_key"])
    assert len(keys) == 1 and len(keys.pop()) == 32


def test_a_device_needs_a_signed_in_session_its_csrf_token_and_a_valid_body(user, caplog):
    client = Client(enforce_csrf_checks=True)
    csrf = client.get(f"{API}session/").json()["csrf_token"]
    body = json.dumps({"platform": "ios", "app_version": "0.10.6"})

    def post(body, **headers):
        return client.post(f"{API}devices/", body, content_type="application/json", headers=headers)

    assert post(body, **{"X-CSRFToken": csrf}).status_code == 401
    client.force_login(user)
    csrf = client.get(f"{API}session/").json()["csrf_token"]
    assert post(body).status_code == 403
    for bad in ("{", "[]", b"\xff", '{"platform": "web"}', '{"platform": "ios", "app_version": 1}'):
        assert post(bad, **{"X-CSRFToken": csrf}).status_code == 400
    response = post(body, **{"X-CSRFToken": csrf})
    assert response.status_code == 201
    secret = response.json()["device_token"]
    device = AppDevice.objects.get()
    assert device.user == user and device.platform == "ios" and device.app_version == "0.10.6"
    assert secret not in str(AppDevice.objects.values()) and secret not in caplog.text


def test_a_person_keeps_ten_devices_and_may_not_add_them_without_end(client, user, monkeypatch):
    def phone():
        one = Client()
        one.force_login(user)
        return register(one)

    first = phone()
    for _ in range(devices.MAX_DEVICES):
        phone()
    assert AppDevice.objects.filter(token_hash__isnull=False).count() == devices.MAX_DEVICES
    client.force_login(user)
    assert as_device(first).status_code == 401
    monkeypatch.setattr("core.app_api.views.REGISTER_RATE", "1/h")
    register(client)
    register(client, status=429)


def waiting_push(tournament, user):
    return OutboundEmail.objects.create(
        tournament=tournament, to_email=user.email, channel="push", kind="change", subject="x"
    )


def test_a_phone_with_notifications_off_stays_in_the_list_until_it_is_signed_out(
    client, user, tournament
):
    """The app gives its token back then, but its page is still signed in."""
    phone, home = Client(headers={"User-Agent": "Mozilla/5.0 (Linux; Android 15)"}), client
    phone.force_login(user)
    home.force_login(user)
    phone.get(f"{API}session/")
    [device] = AppDevice.objects.all()
    assert device.platform == "android"
    secret = register(phone)
    set_push(secret, "tok")
    waiting = waiting_push(tournament, user)
    assert as_device(secret, "delete", "device/").status_code == 204
    waiting.refresh_from_db()
    assert waiting.status == "dropped" and waiting.reason
    assert as_device(secret).status_code == 401
    set_push(secret, "tok", status=401)

    url = reverse("core:profile_device_sign_out", args=[device.pk])
    assert url in home.get("/profile/").content.decode()
    page = home.post(url, follow=True).content.decode()
    card = page[page.index('id="app-devices"') :]
    assert "The app is signed out on that phone." in card and url not in card
    assert phone.get("/profile/").status_code == 302
    assert home.get("/profile/").status_code == 200

    forgotten = AppDevice.objects.create(user=user, platform="ios", session_hash="x")
    old = timezone.now() - devices.KEEP_PAGE_ONLY - dt.timedelta(hours=1)
    AppDevice.objects.filter(pk=forgotten.pk).update(last_seen_at=old)
    assert forgotten not in devices.listed(user)
    devices.prune(timezone.now())
    assert not AppDevice.objects.filter(pk=forgotten.pk).exists()


def test_a_new_token_for_the_same_phone_keeps_its_waiting_messages(client, user, tournament):
    client.force_login(user)
    old = register(client)
    set_push(old, "tok")
    waiting = waiting_push(tournament, user)
    new = register(client)
    waiting.refresh_from_db()
    assert waiting.status == "queued" and AppDevice.objects.count() == 1
    assert [as_device(s).status_code for s in (old, new)] == [401, 200]


def test_a_phone_whose_page_had_ended_leaves_the_list_with_its_token(client, user):
    client.force_login(user)
    secret = register(client)
    client.session.flush()
    assert as_device(secret, "delete", "device/").status_code == 204
    assert not devices.listed(user).exists()


def test_an_app_not_used_for_a_year_still_works_at_the_next_robocup(client, user):
    client.force_login(user)
    secret = register(client)
    for days, kept in ((399, True), (401, False)):
        AppDevice.objects.update(last_seen_at=timezone.now() - dt.timedelta(days=days))
        devices.prune(timezone.now())
        assert AppDevice.objects.exists() is kept
    assert as_device(secret).status_code == 401


def _sign_out(client, user, secret):
    client.post("/accounts/logout/")


def _deactivate(client, user, secret):
    user.is_active = False
    user.save()


def _profile(client, user, secret):
    client.post(sign_out_url(secret))


@pytest.mark.parametrize("end", [_sign_out, _deactivate, _profile])
def test_a_device_ends_with_its_session_itself_or_the_account(client, user, tournament, end):
    client.force_login(user)
    secret = register(client)
    set_push(secret, "tok")
    waiting = waiting_push(tournament, user)
    end(client, user, secret)
    assert as_device(secret).status_code == 401
    set_push(secret, "tok", status=401)
    device = the_device(secret)
    assert device.revoked_at and device.push_token is None
    waiting.refresh_from_db()
    assert waiting.status == "dropped" and waiting.reason


def test_the_profile_page_signs_out_one_phone_and_only_the_callers_own(client, user):
    client.force_login(user)
    phones = Client(), Client()
    for phone in phones:
        phone.force_login(user)
    lost, kept = (register(phone) for phone in phones)
    other = Client()
    other.force_login(get_user_model().objects.create(email="other@example.test"))
    theirs = register(other)
    page = client.get("/profile/").content.decode()
    assert sign_out_url(lost) in page and sign_out_url(theirs) not in page

    forged = Client(enforce_csrf_checks=True)
    forged.force_login(user)
    for refused in (client.get, forged.post, other.post):
        refused(sign_out_url(lost))
    assert as_device(lost).status_code == 200

    client.post(sign_out_url(lost))
    assert [as_device(s).status_code for s in (lost, kept, theirs)] == [401, 200, 200]
    assert client.get("/profile/").status_code == 200
    entry = site_entries().filter(object_pk=the_device(lost).pk).latest("timestamp")
    assert entry.actor == user and "revoked_at" in entry.changes
    assert sign_out_url(lost) not in client.get("/profile/").content.decode()


@pytest.mark.parametrize("linked", [True, False])
def test_a_phone_that_is_signed_out_loses_its_page_and_nothing_else_does(client, user, linked):
    phone, second, home, stranger = (Client() for _ in range(4))
    for one in (phone, second, home, client):
        one.force_login(user)
    stranger.force_login(get_user_model().objects.create(email="other@example.test"))
    lost, kept, theirs = register(phone), register(second), register(stranger)
    if not linked:  # the app signed in again after its old session had ended
        AppDevice.objects.filter(pk=the_device(lost).pk).update(session_hash="")
        phone.get(f"{API}session/")

    stranger.post(sign_out_url(lost))
    assert phone.get("/profile/").status_code == 200
    client.post(sign_out_url(lost))
    pages = [c.get("/profile/").status_code for c in (phone, second, home, client, stranger)]
    assert pages == [302, 200, 200, 200, 200]
    assert [as_device(s).status_code for s in (lost, kept, theirs)] == [401, 200, 200]
    register(phone, status=401)


def test_signing_out_the_phone_in_hand_is_a_normal_sign_out(client, user):
    client.force_login(user)
    secret = register(client)
    client.post(sign_out_url(secret))
    assert not client.get(f"{API}session/").json()["signed_in"]
    assert as_device(secret).status_code == 401


def test_a_device_outlives_its_session_and_follows_a_new_sign_in(client, user):
    client.force_login(user)
    secret, old = register(client), client.session.session_key
    other = Client()
    other.force_login(user)
    other.post("/accounts/logout/")
    assert as_device(secret).status_code == 200, "another session's sign-out is not ours"
    client.session.flush()  # expired and cleared
    client.cookies["sessionid"] = old
    assert as_device(secret).status_code == 200

    # force_login sends no cookies to the signal, so call it as the sign-in does.
    request = client.get("/accounts/login/").wsgi_request
    request.COOKIES["sessionid"] = old
    devices._signed_in(None, request, user)
    assert the_device(secret).session_hash == devices._hash(request.session.session_key)
    request.COOKIES["sessionid"] = request.session.session_key
    devices._signed_in(None, request, get_user_model().objects.create(email="other@example.test"))
    assert as_device(secret).status_code == 401


def test_a_push_token_moves_to_the_device_that_sent_it_last(client, user):
    other = Client()
    for phone in (client, other):
        phone.force_login(user)
    one, two = register(client), register(other)
    set_push(one, "tok")
    set_push(two, "tok")
    assert the_device(one).push_token is None and the_device(two).push_token == "tok"
    set_push(two, None)
    assert the_device(two).push_token is None
    for bad in ("", 5, "x" * 2000, "a\nb"):
        set_push(two, bad, status=400)

    key, secret = Phone().keys
    for encryption, status in (
        ({"key": key, "secret": secret}, 204),
        ({"key": key[:-2], "secret": secret}, 400),
        ({"key": "B" + "A" * 86, "secret": secret}, 400),  # not a point of the curve
        ({"key": key, "secret": secret[:-4]}, 400),
        ({"key": key}, 400),
        ("x", 400),
    ):
        body = {"push_token": "tok", "encryption": encryption}
        assert as_device(two, "patch", "device/", body).status_code == status
        assert the_device(two).push_key == key
    set_push(one, "tok")
    assert not the_device(two).push_key and not the_device(two).push_secret
    as_device(
        two, "patch", "device/", {"push_token": "new", "encryption": {"key": key, "secret": secret}}
    )
    set_push(two, None)
    assert not the_device(two).push_key
    assert as_device(two, "patch", "device/", {}).status_code == 400
    assert as_device("nonsense").status_code == 401
    assert as_device("").status_code == 401


def test_the_calendar_lists_what_is_ahead_in_every_running_tournament(user, client):
    now = timezone.now().replace(microsecond=0)
    referee = RefereeFactory(person__user=user, tournament__timezone="Asia/Tokyo")
    tournament = referee.tournament
    stage = StageFactory(league__tournament=tournament, status="open")

    def match(hours, **fields):
        row = MatchFactory(stage=stage, scheduled_start=now + dt.timedelta(hours=hours), **fields)
        MatchRefereeFactory(match=row, referee=referee)
        return row

    ahead = match(3)
    match(4, status="cancelled")
    report_match(match(5), 1, 0)
    match(-5)

    def event(name, hours, published=True, **fields):
        start = now + dt.timedelta(hours=hours)
        row = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            starts_at=start,
            ends_at=start + dt.timedelta(hours=1),
            published_at=now if published else None,
            **fields,
        )
        row.staff_users.add(user)
        return row

    event("Briefing", 2)
    event("Draft", 2, published=False)
    event("Called off", 2, status="cancelled")
    run = RescueRunFactory(start_time=now + dt.timedelta(hours=1), stage__status="open")
    elsewhere = run.stage.league.tournament
    PersonFactory(tournament=elsewhere, user=user, status="approved")
    run.people.create(user=user)
    done = RescueRunFactory(stage=run.stage, start_time=now + dt.timedelta(hours=2))
    done.people.create(user=user)
    raw(RescueRun.objects.filter(pk=done.pk)).update(status=RescueRun.FINISHED_STATUSES[0])

    client.force_login(user)
    items = as_device(register(client)).json()["items"]
    page = f"/t/{tournament.slug}/my-schedule/"
    assert [(i["key"], i["url"]) for i in items] == [
        (f"{elsewhere.pk}-run-{run.pk}", None),
        (items[1]["key"], page),
        (f"{tournament.pk}-match-{ahead.pk}", page),
    ]
    assert "Briefing" in items[1]["title"] and items[2]["start"].endswith("+09:00")
    assert dt.datetime.fromisoformat(items[2]["start"]) == ahead.scheduled_start
    assert set(items[2]) == {"key", "title", "location", "start", "end", "url"}

    tournament.is_archived = True
    tournament.save()
    secret = register(client)
    assert [i["key"] for i in as_device(secret).json()["items"]] == [items[0]["key"]]


def test_the_calendar_query_does_not_multiply_the_tournaments_tables(user):
    sql = str(_tournaments(user).query)
    outer = sql.split("WHERE", 1)[0]
    assert "JOIN" not in outer and "DISTINCT" not in outer


@pytest.mark.parametrize(
    ("contact", "listed"),
    [("KISS@kiss.example", True), ("k\u0131ss@kiss.example", False)],
)
def test_the_calendar_has_the_teams_of_the_account_address(client, contact, listed):
    user = get_user_model().objects.create(email="kiss@kiss.example")
    match = MatchFactory(
        stage__status="open", scheduled_start=timezone.now() + dt.timedelta(hours=1)
    )
    TeamContact.objects.create(team=match.home_team, email=contact)
    client.force_login(user)
    keys = [item["key"] for item in as_device(register(client)).json()["items"]]
    assert any(f"match-{match.pk}" in key for key in keys) is listed
    assert _tournaments(user).exists() is listed
