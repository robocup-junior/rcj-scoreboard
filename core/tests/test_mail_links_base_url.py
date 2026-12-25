"""Links in mail and calendar feeds use the address of the running instance (#184, OUT-014):
a test instance without ``PUBLIC_BASE_URL`` (here a review server on port 8040) links to
itself, not to ``http://localhost:8000``."""

from io import StringIO

import pytest
from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core import site_address
from core.ical import links
from core.models import NotificationOptIn, NotificationSettings, OutboundEmail
from core.notifications import outbox
from core.notifications.render import absolute_url
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory, make_applicant
from tests.helpers import decide_data

pytestmark = pytest.mark.django_db

HOST = "review.example.test:8040"
BASE = f"http://{HOST}"


@pytest.fixture
def test_instance(settings):
    settings.MAIL_TEST_MODE = True
    settings.PUBLIC_BASE_URL = ""
    settings.ALLOWED_HOSTS = ["review.example.test"]


def serve_a_page():
    assert Client(HTTP_HOST=HOST).get("/accounts/login/").status_code == 200


def queue_reminder(tournament):
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    NotificationOptIn.objects.create(tournament=tournament, email="a@example.test", source="self")
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    team.contacts.create(email="a@example.test", kind="mentor")
    return OutboundEmail.objects.create(
        tournament=tournament,
        to_email="a@example.test",
        kind=OutboundEmail.Kind.REMINDER,
        send_after=timezone.now(),
        subject="Match at 10:00",
        payload={
            "heading": "Match at 10:00",
            "link_path": "/t/x/",
            "parts": [{"type": "reminder", "scope": None, "line": "Table 3"}],
        },
    )


def test_a_notifier_mail_links_to_the_address_the_instance_is_served_on(test_instance, tournament):
    serve_a_page()
    delivery = queue_reminder(tournament)
    call_command("send_due_notifications", stdout=StringIO())
    delivery.refresh_from_db()
    assert delivery.status == "sent"  # test mode: would have been sent
    bodies = delivery.plain_body + delivery.html_body
    assert f"{BASE}/" in bodies and "localhost" not in bodies
    assert delivery.click_map and all(v.startswith(f"{BASE}/") for v in delivery.click_map.values())


@pytest.mark.sweep
def test_public_base_url_wins_and_nothing_is_remembered(test_instance, settings):
    settings.PUBLIC_BASE_URL = "https://scores.example.org"
    serve_a_page()
    assert site_address.served() == ""
    assert absolute_url("/t/x/") == "https://scores.example.org/t/x/"


def test_in_production_mail_without_public_base_url_still_waits(
    test_instance, settings, tournament
):
    settings.MAIL_TEST_MODE = False
    serve_a_page()
    assert site_address.served() == ""
    delivery = queue_reminder(tournament)
    assert outbox.drain().blocked == "no PUBLIC_BASE_URL"
    delivery.refresh_from_db()
    assert delivery.status == "queued"


@pytest.mark.sweep
def test_a_sign_in_link_in_test_mode_uses_the_same_address(test_instance):
    user = UserFactory(email="vol@example.test")
    Client(HTTP_HOST=HOST).post("/accounts/login/", {"email": user.email})
    [message] = mail.outbox
    assert f"{BASE}{reverse('accounts:verify')}" in message.body
    assert absolute_url("/") == f"{BASE}/"  # what the notifier builds from here on


def test_a_volunteer_request_mail_in_test_mode_uses_the_same_address(
    test_instance, tournament, host
):
    person = make_applicant(tournament=tournament, referee=False)
    client = Client(HTTP_HOST=HOST)
    client.force_login(host)
    decide = reverse(
        "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    assert client.post(decide, decide_data(person, "approve")).status_code == 302
    # A test instance delivers nothing: the mail is the row of the mail log. An approval
    # without a role pick gives the first wish, so it is the role mail.
    row = OutboundEmail.objects.get()
    page = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert f"{BASE}{page}" in row.html_body
    assert absolute_url(page) == f"{BASE}{page}"


def test_calendar_feed_links_use_the_same_address(test_instance, tournament, host):
    link = links.get_or_create_link(tournament, "event")[0]
    client = Client(HTTP_HOST=HOST)
    client.force_login(host)
    page = client.get(reverse("tournament:ical_links", kwargs={"slug": tournament.slug}))
    feed = f"{BASE}{reverse('core:ical_feed', args=[link.token])}"
    assert feed in page.content.decode()
    assert links.feed_url(link) == feed  # built without a request, too
