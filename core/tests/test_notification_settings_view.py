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
    "reminder_lead_minutes": "30",
    "changes_enabled": "on",
    "batch_minutes": "10",
    "quiet_start": "22:00",
    "quiet_end": "07:00",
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
def test_enabling_is_refused_without_a_base_url(host_client):
    response = host_client.post(host_client.url, {**VALID, "enabled": "on"})
    assert response.status_code == 400
    assert b"PUBLIC_BASE_URL" in response.content
    assert not NotificationSettings.objects.exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"reminder_lead_minutes": "4"},
        {"reminder_lead_minutes": "241"},
        {"batch_minutes": "61"},
        {"quiet_end": ""},
    ],
)
def test_ranges_and_quiet_hours_are_validated(host_client, bad):
    response = host_client.post(host_client.url, {**VALID, **bad})
    assert response.status_code == 400


def test_both_quiet_times_empty_means_no_quiet_hours(host_client):
    host_client.post(host_client.url, {**VALID, "quiet_start": "", "quiet_end": ""})
    conf = NotificationSettings.objects.get()
    assert conf.quiet_start is None and conf.quiet_end is None


def test_a_non_host_is_refused(client):
    tournament = TournamentFactory()
    client.force_login(make_caller("referee", tournament))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    assert client.get(url).status_code in (403, 404)


def test_notifier_status_and_unset_plan_use_host_words(host_client):
    html = host_client.get(host_client.url).content.decode()
    assert "manage.py" not in html and "notifier runs" not in html
    assert "Save reminders" in html and "never send a reminder by hand" in html


def test_batching_window_defaults_to_three_minutes():
    assert NotificationSettings._meta.get_field("batch_minutes").default == 3
