import pytest
from auditlog.models import LogEntry
from django.test import override_settings
from django.urls import reverse

from core.models import NotificationSettings, NotifierStatus
from core.tests.factories import TournamentFactory
from core.tests.notification_settings_helpers import VALID
from tests.helpers import make_caller

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def host_client(client):
    tournament = TournamentFactory()
    client.force_login(make_caller("host", tournament))
    client.tournament = tournament
    client.url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    return client


def test_the_settings_page_shows_defaults_validates_and_enables_after_a_confirmation(host_client):
    response = host_client.get(host_client.url)
    assert response.status_code == 200
    assert not NotificationSettings.objects.exists()
    assert b"Nothing is sending" in response.content
    html = response.content.decode()
    assert "manage.py" not in html and "notifier runs" not in html, "host words"
    assert "data-reminder-step" in html and "you never send one by hand" in html
    for test_mode, text in ((True, b"Test mode"), (False, b"Production")):
        with override_settings(MAIL_TEST_MODE=test_mode):
            page = host_client.get(host_client.url)
        assert text in page.content and b'name="mail_test_mode"' not in page.content

    response = host_client.post(host_client.url, {**VALID, "batch_minutes": "61"})
    assert response.status_code == 400, "ranges are validated"

    with override_settings(PUBLIC_BASE_URL="https://x.example.test"):
        first = host_client.post(host_client.url, {**VALID, "enabled": "on"})
    assert first.status_code == 200  # the confirm page with counts comes first
    assert b"base-url-missing" not in first.content, "no red line when the base URL is set"

    with override_settings(PUBLIC_BASE_URL=""):
        first = host_client.post(host_client.url, {**VALID, "enabled": "on"})
        assert first.status_code == 200  # never a form error: the confirmation says what happens
        assert b"alert-danger" in first.content and b"PUBLIC_BASE_URL is not set" in first.content
        assert not NotificationSettings.objects.exists()
        form = {**VALID, "enabled": "on", "confirm_enable": "0"}
        assert host_client.post(host_client.url, form).status_code == 302
    conf = NotificationSettings.objects.get(tournament=host_client.tournament)
    assert conf.enabled and conf.enabled_at and conf.enabled_by is not None
    assert LogEntry.objects.filter(
        additional_data__tournament_id=host_client.tournament.pk,
        content_type__model="notificationsettings",
    ).exists()


@pytest.mark.sweep
@pytest.mark.sending_switch
def test_a_host_sees_that_sending_is_switched_off_although_the_scheduler_runs(host_client):
    from django.utils import timezone

    from core.models import SiteSettings

    NotifierStatus.objects.create(pk=1, last_pass_at=timezone.now())
    off = host_client.get(host_client.url).content
    assert b'id="sending-off"' in off and b"Running" not in off

    SiteSettings(mail_sending_enabled=True).save()
    on = host_client.get(host_client.url).content
    assert b'id="sending-off"' not in on and b"Running" in on


@pytest.mark.sweep
def test_the_test_mode_strip_shows_to_every_signed_in_user_and_the_settings_stay_host_only(client):
    tournament = TournamentFactory()
    client.force_login(make_caller("referee", tournament))
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    assert client.get(url).status_code in (403, 404), "a non-host is refused"
    with override_settings(MAIL_TEST_MODE=True):
        page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert b"Sending notifications &amp; e-mails disabled" in page.content
    with override_settings(MAIL_TEST_MODE=False):
        page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert b"test-mode-strip" not in page.content
    client.logout()
    with override_settings(MAIL_TEST_MODE=True):
        assert b"test-mode-strip" not in client.get("/accounts/login/").content
