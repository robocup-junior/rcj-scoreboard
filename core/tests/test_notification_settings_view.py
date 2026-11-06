import pytest
from auditlog.models import LogEntry
from django.test import override_settings
from django.urls import reverse

from core.models import NotificationSettings, NotifierStatus
from core.tests.factories import TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

VALID = {
    "reminders_enabled": "on",
    "changes_enabled": "on",
    "batch_minutes": "10",
    "urgent_minutes": "60",
}


@pytest.fixture
def host_client(client):
    tournament = TournamentFactory()
    client.force_login(make_caller("host", tournament))
    client.tournament = tournament
    client.url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    return client


def test_get_shows_defaults_and_creates_nothing(host_client):
    response = host_client.get(host_client.url)
    assert response.status_code == 200
    assert not NotificationSettings.objects.exists()
    assert b"Nothing is sending" in response.content


def test_a_recent_pass_shows_as_running(host_client):
    from django.utils import timezone

    NotifierStatus.objects.create(pk=1, last_pass_at=timezone.now())
    assert b"Running" in host_client.get(host_client.url).content


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_enabling_records_who_and_is_audited(host_client):
    first = host_client.post(host_client.url, {**VALID, "enabled": "on"})
    assert first.status_code == 200  # the confirm page with counts comes first
    response = host_client.post(host_client.url, {**VALID, "enabled": "on", "confirm_enable": "0"})
    assert response.status_code == 302
    conf = NotificationSettings.objects.get(tournament=host_client.tournament)
    assert conf.enabled and conf.enabled_at and conf.enabled_by is not None
    assert LogEntry.objects.filter(
        additional_data__tournament_id=host_client.tournament.pk,
        content_type__model="notificationsettings",
    ).exists()


@override_settings(PUBLIC_BASE_URL="")
def test_enabling_without_a_base_url_saves_after_a_red_confirmation(host_client):
    first = host_client.post(host_client.url, {**VALID, "enabled": "on"})
    assert first.status_code == 200  # never a form error: the confirmation says what happens
    assert b"alert-danger" in first.content and b"PUBLIC_BASE_URL is not set" in first.content
    assert not NotificationSettings.objects.exists()
    second = host_client.post(host_client.url, {**VALID, "enabled": "on", "confirm_enable": "0"})
    assert second.status_code == 302
    assert NotificationSettings.objects.get().enabled


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_the_confirmation_has_no_red_line_when_the_base_url_is_set(host_client):
    first = host_client.post(host_client.url, {**VALID, "enabled": "on"})
    assert b"base-url-missing" not in first.content


@pytest.mark.parametrize(
    "bad",
    [
        {"batch_minutes": "61"},
        {"urgent_minutes": "1441"},
    ],
)
def test_ranges_are_validated(host_client, bad):
    response = host_client.post(host_client.url, {**VALID, **bad})
    assert response.status_code == 400


def test_a_non_host_is_refused(client):
    tournament = TournamentFactory()
    client.force_login(make_caller("referee", tournament))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    assert client.get(url).status_code in (403, 404)


def test_batching_window_defaults_to_three_minutes():
    assert NotificationSettings._meta.get_field("batch_minutes").default == 3


def test_the_urgent_window_saves(host_client):
    assert host_client.post(host_client.url, {**VALID, "urgent_minutes": "90"}).status_code == 302
    assert NotificationSettings.objects.get().urgent_minutes == 90


def test_the_urgent_window_defaults_to_an_hour():
    assert NotificationSettings().urgent_minutes == 60
