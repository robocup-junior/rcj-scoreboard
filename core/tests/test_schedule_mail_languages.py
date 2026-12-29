"""Schedule mails in the reader's language (Shape 63)."""

import pytest
from django.utils import translation

from core.models import NotificationOptIn, OutboundEmail
from core.notifications import optin as optins
from core.notifications.render import render_delivery
from core.tests.factories import UserFactory
from core.tests.notification_planner_helpers import at, deliveries, plan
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
    assert mails["h@example.test"].payload["language"] == "de"
    assert "Do 14" in mails["h@example.test"].subject
    assert mails["a@example.test"].payload["language"] == "en"
    with translation.override("de"):  # whoever causes the mail does not matter
        other = render_delivery(mails["a@example.test"])
    assert other.subject == "Reminder: Soccer match against Home FC at Thu 14 Mar 14:00 UTC"
    assert "You get this because an organizer" in other.plain


def test_without_an_account_the_main_language_counts(world):
    world.tournament.main_language = "de"
    world.tournament.save(update_fields=["main_language"])
    plan(world, at(8))
    plan(world, at(13, 35))
    assert _one("reminder").payload["language"] == "de"


def test_a_mail_queued_before_languages_were_stored_stays_in_english(german):
    mail = OutboundEmail(
        tournament=german.tournament, to_email="h@example.test", subject="Old", payload={}
    )
    with translation.override("de"):
        assert "You get this because" in render_delivery(mail).plain


def test_the_welcome_mail_is_in_the_readers_language(german):
    optin = NotificationOptIn.objects.get(email="h@example.test")
    mail = optins.queue_welcome(optin, force=True)
    assert mail.payload["language"] == "de"
