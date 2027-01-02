"""Notices as push messages: planning, sending, and what Google's answers do (#746)."""

import base64
import datetime as dt
import json
from types import SimpleNamespace

import pytest
import urllib3
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from core.app_api import devices
from core.models import AppDevice, NotificationOptIn, OutboundEmail
from core.notifications.archive import drop_queued_mail
from core.notifications.optin import record_optin
from core.notifications.planner import plan_tournament
from core.notifications.push import fcm, message, webpush
from core.notifications.push.drain import drain_push
from core.tests.factories import UserFactory
from core.tests.notification_planner_helpers import at, move
from core.tests.notification_planner_helpers import world as world
from core.tests.push_phone import Phone, private_key
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


PHONE = Phone()
ANDROID = AppDevice(platform="android", push_key=PHONE.keys[0], push_secret=PHONE.keys[1])


class Google:
    """The HTTP pool of the sender: records each message, answers by token."""

    def __init__(self, answers=None):
        self.answers, self.messages = answers or {}, []

    def request(self, method, url, body, headers, **kwargs):
        sent = json.loads(body)["message"]
        self.messages.append(sent)
        answer = self.answers.get(sent["token"], (200, {}))
        if isinstance(answer, Exception):
            raise answer
        status, data = answer
        return SimpleNamespace(
            status=status, data=json.dumps(data).encode(), headers={"Retry-After": "3600"}
        )

    @property
    def tokens(self):
        return [m["token"] for m in self.messages]


def sender(google):
    return fcm.Sender(google, SimpleNamespace(valid=True, token="access"), "project")


def refusal(status, code, field=None):
    details = [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": code}]
    if field:
        violations = [{"field": field}]
        details.append(
            {"@type": "type.googleapis.com/google.rpc.BadRequest", "fieldViolations": violations}
        )
    return status, {"error": {"status": code, "message": "secret-token", "details": details}}


@pytest.fixture
def phones(world):
    """The mentor of Home FC has two phones with push on, and no e-mail opt-in."""
    NotificationOptIn.objects.all().delete()
    person = UserFactory(email="h@example.test")
    found = []
    for name in ("one", "two"):
        device = the = AppDevice.objects.create(user=person, platform="ios", token_hash=name)
        devices.set_push_token(the, name, PHONE.keys)
        found.append(device)
    return found


def plan(world, now):
    plan_tournament(world.tournament, now, channel="push")


def rows(**kw):
    return OutboundEmail.objects.filter(channel="push", **kw).order_by("pk")


def queue_reminder(world):
    plan(world, at(8))
    assert not rows(), "the first pass takes the schedule as known"
    plan(world, at(13, 30))


def test_a_reminder_goes_once_to_each_phone_without_the_email_opt_in(world, phones):
    queue_reminder(world)
    plan(world, at(13, 31))
    [row] = rows()
    assert row.to_email == "h@example.test" and list(row.teams.all()) == [world.home]
    assert OutboundEmail.objects.count() == 1 and not NotificationOptIn.objects.exists()
    google = Google()
    for _ in range(2):
        drain_push(at(13, 31), sender=sender(google))
    assert google.tokens == ["one", "two"]
    row.refresh_from_db()
    assert (row.status, row.reason) == ("sent", "")
    sent = google.messages[0]
    read = PHONE.read(sent)
    assert "Away FC" in read["body"]
    assert read["type"] == "reminder" and read["path"].startswith("/t/")
    assert sent["notification"]["title"] == "News from the scoreboard"
    assert sent["apns"]["payload"]["aps"]["mutable-content"] == 1
    assert "Away" not in json.dumps(sent) and "/t/" not in json.dumps(sent)
    assert sent["android"]["ttl"] == f"{29 * 60}s"
    assert sent["apns"]["headers"]["apns-expiration"] == str(int(at(14).timestamp()))


@pytest.mark.parametrize("off", ["push", "switch", "archived"])
def test_nothing_is_planned_or_sent_when_push_the_tournament_or_its_switch_is_off(
    world, phones, off
):
    queue_reminder(world)
    if off == "push":
        for device in phones:
            devices.set_push_token(device, None)
    elif off == "switch":
        world.conf.enabled = False
        world.conf.save()
    else:
        world.tournament.is_archived = True
        world.tournament.save()
    google = Google()
    drain_push(at(13, 31), sender=sender(google))
    assert not google.messages and all(r.status == "dropped" and r.reason for r in rows())
    count = rows().count()
    move(world, 15)
    if off != "archived":
        plan(world, at(14, 40))
    assert rows().count() == count


def test_a_change_is_batched_and_names_the_item_with_its_new_time(world, phones):
    plan(world, at(8))
    move(world, 16)
    plan(world, at(8, 1))
    assert not rows(), "changes wait for the batch window, as in mail"
    plan(world, at(8, 30))
    google = Google()
    drain_push(at(8, 30), sender=sender(google))
    assert google.tokens == ["one", "two"]
    read = PHONE.read(google.messages[0])
    assert read["type"] == "change" and "16:00" in read["body"]


def test_dont_send_on_a_held_change_covers_the_phones(world, phones, client, monkeypatch):
    record_optin(world.tournament, "h@example.test", source="host")

    def both(now):
        plan_tournament(world.tournament, now)
        plan(world, now)

    both(at(8))
    move(world, 16)
    both(at(9))
    monkeypatch.setattr("django.utils.timezone.now", lambda: at(9, 1))
    client.force_login(make_caller("host", world.tournament))
    url = reverse("tournament:mail_outgoing_action", args=[world.tournament.slug])
    client.post(url, {"row": "held-h@example.test", "do": "dont_send"})
    both(at(9, 30))
    assert not OutboundEmail.objects.filter(status="queued")


def test_switching_push_on_again_brings_nothing_old(world, phones):
    plan(world, at(8))
    for device in phones:
        devices.set_push_token(device, None)
    move(world, 16)
    devices.set_push_token(phones[0], "new")
    for now in (at(9), at(9, 30), at(10)):
        plan(world, now)
    assert not rows()


@pytest.mark.parametrize(
    ("answer", "alone", "token_kept", "waits"),
    [
        (refusal(404, "UNREGISTERED"), "error", False, None),
        (refusal(403, "SENDER_ID_MISMATCH"), "error", False, None),
        (refusal(400, "INVALID_ARGUMENT", "message.token"), "error", False, None),
        (refusal(400, "INVALID_ARGUMENT", "message.data"), "error", True, None),
        ((404, {}), "error", True, None),
        (refusal(401, "THIRD_PARTY_AUTH_ERROR"), "error", True, None),
        (refusal(503, "UNAVAILABLE"), "queued", True, dt.timedelta(hours=1)),
        (refusal(429, "QUOTA_EXCEEDED"), "queued", True, dt.timedelta(hours=1)),
        (urllib3.exceptions.ProtocolError("x"), "queued", True, dt.timedelta(minutes=2)),
    ],
)
def test_a_phone_that_fails_does_not_hold_back_or_repeat_the_other(
    world, phones, caplog, answer, alone, token_kept, waits
):
    queue_reminder(world)
    google = Google({"one": answer})
    drain_push(at(13, 31), sender=sender(google))
    drain_push(at(13, 31), sender=sender(google))
    assert google.tokens == ["one", "two"]
    [row] = rows()
    assert row.status == ("queued" if waits else "sent") and row.reason
    assert waits is None or row.send_after == at(13, 31) + waits
    assert "secret-token" not in row.reason + caplog.text
    phones[0].refresh_from_db()
    assert phones[0].push_token == ("one" if token_kept else None)

    if waits:  # once the first takes it, the message is sent; the second gets no other one
        google.answers.clear()
        rows().update(send_after=at(13, 40))
        drain_push(at(13, 40), sender=sender(google))
        assert google.tokens == ["one", "two", "one"]
        row.refresh_from_db()
        assert (row.status, row.reason) == ("sent", "")
    else:
        assert row.reason == "1 of 2 phones did not take it."


@pytest.mark.parametrize("end", ["late", "off", "dont_send", "archived"])
def test_a_retry_that_no_longer_fits_stays_sent_for_the_phone_that_took_it(
    world, phones, client, end
):
    queue_reminder(world)
    google = Google({"one": refusal(503, "UNAVAILABLE")})
    drain_push(at(13, 31), sender=sender(google))
    [row] = rows()
    assert row.status == "queued" and row.reached_a_phone
    google.answers.clear()
    if end == "off":
        for device in phones:
            devices.set_push_token(device, None)
    elif end == "dont_send":
        client.force_login(make_caller("host", world.tournament))
        url = reverse("tournament:mail_outgoing_action", args=[world.tournament.slug])
        client.post(url, {"row": f"mail-{row.pk}", "do": "dont_send"})
    elif end == "archived":
        drop_queued_mail(world.tournament)
    drain_push(at(14, 40), sender=sender(google))
    assert google.tokens == ["one", "two"], "the match has started, or the person said no"
    row.refresh_from_db()
    assert row.status == "sent" and row.reason.startswith("Not sent to the person's other phones")


@pytest.mark.parametrize("stopped", ["phone", "row"])
def test_what_is_stopped_while_the_first_phone_is_tried_does_not_reach_the_second(
    world, phones, stopped
):
    queue_reminder(world)

    class Slow(Google):
        def request(self, *args, **kwargs):
            if stopped == "phone":
                devices.revoke(AppDevice.objects.filter(pk=phones[1].pk))
            else:
                rows().update(status="dropped", reason="Stopped.")
            return super().request(*args, **kwargs)

    google = Slow()
    drain_push(at(13, 31), sender=sender(google))
    assert google.tokens == ["one"]
    [row] = rows()
    assert row.status == ("sent" if stopped == "phone" else "dropped")


def test_a_phone_without_a_key_is_named_on_the_message(world, phones):
    queue_reminder(world)
    devices.set_push_token(phones[0], "one")
    drain_push(at(13, 31), sender=sender(Google()))
    assert [r.reason for r in rows()] == ["1 of 2 phones show only that there is news."]


def test_the_lookup_counts_the_phones_of_people_in_the_tournament_only(world, phones, client):
    stranger = UserFactory(email="stranger@example.test")
    phone = AppDevice.objects.create(user=stranger, platform="ios", token_hash="s")
    devices.set_push_token(phone, "s", PHONE.keys)
    client.force_login(make_caller("host", world.tournament))
    url = reverse("tournament:notification_lookup", args=[world.tournament.slug])
    for email, line in (("h@example.test", "on 2 phones"), ("stranger@example.test", None)):
        page = client.get(url, {"email": email}).content.decode()
        assert ("<strong>Push:</strong>" in page) is bool(line) and (line or "") in page


def test_a_message_no_phone_took_is_not_shown_as_sent(world, phones):
    queue_reminder(world)
    google = Google({"one": refusal(404, "UNREGISTERED"), "two": refusal(404, "UNREGISTERED")})
    drain_push(at(13, 31), sender=sender(google))
    [row] = rows()
    assert row.status == "error" and "no longer takes notifications" in row.reason


def test_mail_and_push_do_not_send_or_count_each_other(world, phones, client, monkeypatch):
    from core.notifications import outbox

    record_optin(world.tournament, "h@example.test", source="host")
    plan_tournament(world.tournament, at(8))
    queue_reminder(world)
    plan_tournament(world.tournament, at(13, 30))
    mail = OutboundEmail.objects.get(channel="email", kind="reminder")
    [push] = rows()
    claimed, _blocked = outbox._claim(at(13, 31), dry_run=False)
    assert mail in claimed and push not in claimed
    google = Google()
    drain_push(at(13, 31), sender=sender(google))
    assert google.tokens == ["one", "two"]

    monkeypatch.setattr("django.utils.timezone.now", lambda: at(13, 32))
    client.force_login(make_caller("host", world.tournament))
    url = reverse("tournament:mail_outgoing", args=[world.tournament.slug])
    detail = reverse("tournament:mail_detail", args=[world.tournament.slug, push.pk])
    rows().update(created_at=at(13, 31), sent_at=at(13, 31))
    assert detail in client.get(url, {"channel": "push"}).content.decode()
    assert detail not in client.get(url, {"channel": "email"}).content.decode()
    assert "Away FC" in client.get(detail).content.decode()
    mail_detail = reverse("tournament:mail_detail", args=[world.tournament.slug, mail.pk])
    readers = {"soccer.committee": True, "rescue.committee": False, "referee": False}
    for caller, reads in readers.items():
        client.force_login(make_caller(caller, world.tournament))
        assert (client.get(detail).status_code == 200) is reads, caller
        assert (client.get(mail_detail).status_code == 200) is reads, "as for the mail"


def test_a_change_held_for_phones_only_is_listed_and_can_be_stopped(
    world, phones, client, monkeypatch
):
    plan(world, at(8))
    move(world, 16)
    plan(world, at(9))
    monkeypatch.setattr("django.utils.timezone.now", lambda: at(9, 1))
    client.force_login(make_caller("host", world.tournament))
    slug = [world.tournament.slug]
    page = client.get(reverse("tournament:mail_outgoing", args=slug)).content.decode()
    assert "heldpush-h%40example.test" in page
    client.post(
        reverse("tournament:mail_outgoing_action", args=slug),
        {"row": "heldpush-h@example.test", "do": "dont_send"},
    )
    plan(world, at(9, 30))
    assert [r.status for r in rows()] == ["dropped"]


def test_without_a_service_account_rows_end_with_the_reason(world, phones, admin_client):
    queue_reminder(world)
    rows().update(created_at=timezone.now())
    drain_push(at(13, 31))
    assert {(r.status, r.reason) for r in rows()} == {
        ("error", "No push service account key is set in Site settings.")
    }
    page = admin_client.get(reverse("admin:core_sitesettings_add")).content.decode()
    assert "UTC: No push service account key is set" in page
    rows().update(reason="The phone no longer takes notifications (UNREGISTERED).")
    page = admin_client.get(reverse("admin:core_sitesettings_add")).content.decode()
    assert "None in the last 7 days." in page


def test_a_pass_sends_push_and_a_retry_ends_after_the_last_attempt(
    world, phones, monkeypatch, settings
):
    from core.notifications.passes import run_pass

    google = Google({"one": refusal(500, "INTERNAL"), "two": refusal(500, "INTERNAL")})
    monkeypatch.setattr(fcm, "configured_sender", lambda: sender(google))
    queue_reminder(world)
    rows().update(attempts=3)
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
    monkeypatch.setattr("django.utils.timezone.now", lambda: at(13, 32))
    result = run_pass(at(13, 32))
    assert result.drain.sent == 0 and not result.error, "the mail's numbers are about mail"
    assert [r.status for r in rows()] == ["error"]


def test_a_message_and_the_place_in_it_follow_the_readers_language(world, phones, monkeypatch):
    world.tournament.other_languages = ["de"]
    world.tournament.save(update_fields=["other_languages"])
    UserFactory._meta.model.objects.filter(email="h@example.test").update(language="de")
    queue_reminder(world)
    google = Google()
    drain_push(at(13, 31), sender=sender(google))
    assert "Do 14" in PHONE.read(google.messages[0])["body"]

    monkeypatch.setattr(message, "gettext", lambda text: {"Field": "Feld"}.get(text, text))
    change = {"item": "Spiel", "rows": [{"label": "Feld", "new": "Halle 2"}]}
    payload = {"language": "de", "parts": [{"line": "Spiel", "change": change}]}
    row = SimpleNamespace(kind="change", subject="Neu", payload=payload)
    assert PHONE.read(message.for_row(row, ANDROID, at(8)))["body"] == "Spiel, Halle 2"


def test_long_names_are_cut_so_the_message_fits():
    text = '"Žilina" ' * 900
    parts = [
        {"line": text, "change": {"item": text, "rows": [{"label": "Field", "new": text}]}}
    ] * 5
    row = SimpleNamespace(
        kind="change",
        subject=text,
        payload={"parts": parts, "link_path": "/" + "x" * 499},
    )
    built = message.for_row(row, ANDROID, at(8))
    assert len(json.dumps(built).encode()) < 4096
    assert PHONE.read(built)["body"].endswith("and 2 more")
    row.payload["link_path"] += "x"
    assert PHONE.read(message.for_row(row, ANDROID, at(8)))["path"] == "/"


def test_the_encryption_gives_the_example_of_rfc_8291():
    receiver = Phone(
        private_key("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"),
        base64.urlsafe_b64decode("BTBZMqHH6r4Tts7J_aSIgg=="),
    )
    sealed = webpush._encrypt(
        b"When I grow up, I want to be a watermelon\x02",
        *receiver.keys,
        private_key("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"),
        base64.urlsafe_b64decode("DGv6ra1nlYgDCS1FRnbzlw=="),
    )
    assert webpush.encode(sealed) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS"
        "6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Q"
        "ulcy4a-fN"
    )


def test_what_google_sees_of_a_message():
    """Never the text: also not its length, nor for a phone without a key."""

    def built(platform, keys, body):
        device = AppDevice(platform=platform, push_key=keys[0], push_secret=keys[1])
        return message.build(device, title="T", body=body, kind="test", path="/t/x/", now=at(8))

    short, long = (built("android", PHONE.keys, body) for body in ("a", "b" * 500))
    assert "notification" not in short, "the app shows it itself"
    assert len(short["data"]["encrypted"]) == len(long["data"]["encrypted"])
    for platform in ("android", "ios"):
        plain = built(platform, devices.NO_KEYS, "secret text")
        assert plain["notification"]["body"] == "Open the app to read it."
        assert plain["data"] == {"path": "/app/"} and "secret text" not in json.dumps(plain)


def test_the_test_push_command_names_each_device_but_no_token(phones, monkeypatch, capsys):
    google = Google({"two": refusal(404, "UNREGISTERED")})
    monkeypatch.setattr(fcm, "configured_sender", lambda: sender(google))
    with pytest.raises(CommandError, match="1 of 2"):
        call_command("send_test_push", "H@example.test")
    out = capsys.readouterr().out
    assert out.count("accepted") == 2 and "UNREGISTERED" in out
    assert "one" not in out.replace("iPhone", "") and "two" not in out
