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


def test_notifier_status_and_unset_plan_use_host_words(host_client):
    html = host_client.get(host_client.url).content.decode()
    assert "manage.py" not in html and "notifier runs" not in html
    assert "Save reminders" in html and "never send a reminder by hand" in html


def test_batching_window_defaults_to_three_minutes():
    assert NotificationSettings._meta.get_field("batch_minutes").default == 3


def test_the_urgent_window_saves(host_client):
    assert host_client.post(host_client.url, {**VALID, "urgent_minutes": "90"}).status_code == 302
    assert NotificationSettings.objects.get().urgent_minutes == 90


def test_the_urgent_window_defaults_to_an_hour():
    assert NotificationSettings().urgent_minutes == 60


@pytest.mark.parametrize(("test_mode", "text"), [(True, b"Test mode"), (False, b"Production")])
def test_the_settings_page_shows_the_mail_mode_read_only(host_client, test_mode, text):
    with override_settings(MAIL_TEST_MODE=test_mode):
        page = host_client.get(host_client.url)
    assert text in page.content and b'name="mail_test_mode"' not in page.content


def test_the_test_mode_strip_shows_on_any_page_for_every_signed_in_user(client):
    tournament = TournamentFactory()
    client.force_login(make_caller("referee", tournament))
    with override_settings(MAIL_TEST_MODE=True):
        page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert b"Test mode: nothing is delivered" in page.content
    with override_settings(MAIL_TEST_MODE=False):
        page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert b"test-mode-strip" not in page.content


def test_the_test_mode_strip_is_not_shown_to_visitors(client):
    with override_settings(MAIL_TEST_MODE=True):
        assert b"test-mode-strip" not in client.get("/accounts/login/").content


def test_the_context_processor_needs_a_signed_in_user(rf):
    from django.contrib.auth.models import AnonymousUser

    from core.context_processors import mail_test_mode

    request = rf.get("/")
    request.user = AnonymousUser()
    with override_settings(MAIL_TEST_MODE=True):
        assert mail_test_mode(request) == {"mail_test_mode": False}
