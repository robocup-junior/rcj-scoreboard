"""Schedule mails in the reader's language (Shape 63)."""

import pytest
from django.utils import translation

from core.models import NotificationOptIn, OutboundEmail
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.render import render_delivery
from core.tests.factories import FieldFactory, UserFactory
from core.tests.notification_planner_helpers import at, change_world, deliveries, move, plan
from core.tests.notification_planner_helpers import world as world

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _address(settings):
    settings.PUBLIC_BASE_URL = "https://scores.example"


@pytest.fixture
def german(world):
    """The tournament writes German too, and the mentor of Home FC reads it."""
    world.tournament.other_languages = ["de"]
    world.tournament.save(update_fields=["other_languages"])
    UserFactory(email="H@example.test", language="de")
    return world


def _one(kind):
    [delivery] = deliveries(kind)
    return delivery


def test_a_reminder_is_worded_and_rendered_in_the_readers_language(german):
    optins.record_optin(german.tournament, "a@example.test", source="host")
    german.away.contacts.create(email="a@example.test", kind="mentor")
    plan(german, at(8))
    plan(german, at(13, 35))
    mails = {mail.to_email: mail for mail in deliveries("reminder")}
    mail = render_delivery(mails["h@example.test"])
    assert mail.subject == "Erinnerung: Soccer-Spiel gegen Away FC, Do 14. Mär 14:00 UTC"
    assert "Deinen Zeitplan öffnen" in mail.html and "Du bekommst diese E-Mail, weil" in mail.plain
    with translation.override("de"):  # whoever causes the mail does not matter
        other = render_delivery(mails["a@example.test"])
    assert other.subject == "Reminder: Soccer match against Home FC at Thu 14 Mar 14:00 UTC"
    assert "You get this because an organizer" in other.plain


def test_a_change_notice_translates_the_labels_and_keeps_the_facts_the_same(german):
    change_world(german)
    move(german, 17)
    plan(german, at(9))
    plan(german, at(9, 15))
    mail = _one("change")
    assert mail.subject == f"Änderung im Zeitplan von {german.tournament.name}"
    assert "&#" not in render_delivery(mail).plain
    assert "Uhrzeit: Do 14. Mär 14:00 UTC → Do 14. Mär 17:00 UTC" in mail.payload["lines"][0]
    # A new language is no change to the schedule.
    german.tournament.other_languages = []
    german.tournament.save(update_fields=["other_languages"])
    plan(german, at(10))
    plan(german, at(10, 15))
    assert _one("change") == mail


def test_a_waiting_reminder_is_refreshed_in_its_language(german):
    plan(german, at(8))
    move(german, 15)
    plan(german, at(14, 40))
    german.match.refresh_from_db()
    german.match.field = FieldFactory(tournament=german.tournament, name="Table updated")
    german.match.save(update_fields=["field"])
    outbox.drain(at(14, 41))
    mail = _one("reminder")
    now, changed = mail.payload["lines"]
    assert mail.status == "sent" and "Table updated" in now
    assert mail.subject == "Erinnerung: Soccer-Spiel gegen Away FC, Do 14. Mär 15:00 UTC"
    assert changed.startswith("Geändert seit der letzten Nachricht: ") and "Feld: " in changed


def test_without_an_account_the_main_language_counts(world):
    world.tournament.main_language = "de"
    world.tournament.save(update_fields=["main_language"])
    plan(world, at(8))
    plan(world, at(13, 35))
    assert _one("reminder").subject.startswith("Erinnerung: ")


def test_a_mail_queued_before_languages_were_stored_stays_in_english(german):
    mail = OutboundEmail(
        tournament=german.tournament, to_email="h@example.test", subject="Old", payload={}
    )
    with translation.override("de"):
        assert "You get this because" in render_delivery(mail).plain


def test_the_welcome_mail_is_in_the_readers_language(german):
    optin = NotificationOptIn.objects.get(email="h@example.test")
    mail = optins.queue_welcome(optin, force=True)
    assert mail.subject == f"E-Mails zum Zeitplan von {german.tournament.name}"
    assert mail.payload["language"] == "de"
