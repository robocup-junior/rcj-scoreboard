"""The Firebase project in Site settings: what is checked, and that the key never comes back (#746)."""

import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.activity.audit import site_entries
from core.models import AppDevice, SiteSettings
from core.notifications.push import config, fcm, trial

pytestmark = pytest.mark.django_db

ADD = "admin:core_sitesettings_add"
VALUES = {
    "push_project_id": "rcj-test",
    "push_sender_id": "123",
    "push_android_api_key": "public-key",
    "push_android_app_id": "1:123:android:abc",
}


@pytest.fixture(scope="module")
def private_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def key(private_key):
    return {
        "type": "service_account",
        "project_id": "rcj-test",
        "private_key_id": "0123456789abcdef",
        "private_key": private_key,
        "client_email": "push@rcj-test.iam.gserviceaccount.com",
        "token_uri": config.TOKEN_URI,
    }


def upload(info):
    data = info if isinstance(info, bytes) else json.dumps(info).encode()
    return SimpleUploadedFile("key.json", data, content_type="application/json")


def change(client, **data):
    return client.post(
        reverse("admin:core_sitesettings_change", args=[1]), {**VALUES, **data}, follow=True
    )


def test_the_key_is_stored_encrypted_and_never_shown_or_logged(admin_client, key):
    page = admin_client.post(reverse(ADD), {**VALUES, "push_key": upload(key)}, follow=True)
    site = SiteSettings.objects.get()
    secret = key["private_key"].splitlines()[1]
    assert secret not in site.push_service_account
    assert json.loads(config.unseal(site.push_service_account)) == key
    assert fcm.configured_sender().url.endswith("/projects/rcj-test/messages:send")

    page = admin_client.get(reverse("admin:core_sitesettings_change", args=[1]))
    logged = json.dumps([entry.changes for entry in site_entries()])
    for shown in (page.content.decode(), logged):
        assert "push@rcj-test.iam.gserviceaccount.com, key 01234567" in shown
        assert secret not in shown and site.push_service_account not in shown

    # Saving the page without a file keeps the key; the box removes it.
    change(admin_client, mail_sending_enabled="on")
    kept = SiteSettings.objects.get()
    assert kept.mail_sending_enabled and kept.push_service_account == site.push_service_account
    change(admin_client, remove_push_key="on")
    gone = SiteSettings.objects.get()
    assert (gone.push_service_account, gone.push_service_account_label) == ("", "")


@pytest.mark.parametrize(
    ("spoil", "says"),
    [
        ({"project_id": "other"}, "belongs to the project other"),
        ({"private_key": "topsecret"}, "not a service account key"),
        ({"client_email": None}, "not a service account key"),
        ({"client_email": "a" * 400}, "not a service account key"),
        ({"private_key_id": 12345678}, "not a service account key"),
        ({"token_uri": "https://evil.example/token"}, "not for a Google service account"),
        ({"type": "authorized_user"}, "not for a Google service account"),
        (b"topsecret", "not a service account key"),
        (b"\xff[]", "not a service account key"),
        (b"[]", "not a service account key"),
        (b" " * (config.MAX_KEY_BYTES + 1), "too large"),
    ],
)
def test_a_wrong_key_is_refused_without_quoting_it(admin_client, key, spoil, says):
    data = spoil if isinstance(spoil, bytes) else {**key, **spoil}
    page = admin_client.post(reverse(ADD), {**VALUES, "push_key": upload(data)}).content.decode()
    assert says in page and "topsecret" not in page
    assert "Needed for push" not in page
    assert not SiteSettings.objects.exists()


def test_the_values_fit_each_other_and_the_key_in_use(admin_client, key):
    page = admin_client.post(reverse(ADD), {**VALUES, "push_android_app_id": ""})
    assert "Needed for push on this kind of phone." in page.content.decode()
    admin_client.post(reverse(ADD), {**VALUES, "push_key": upload(key)})
    assert (
        "belongs to the project rcj-test"
        in change(admin_client, push_project_id="other").content.decode()
    )
    assert SiteSettings.objects.get().push_project_id == "rcj-test"


def test_after_a_change_of_the_secret_key_the_settings_say_to_enter_it_again(
    admin_client, key, settings
):
    admin_client.post(reverse(ADD), {**VALUES, "push_key": upload(key)})
    settings.SECRET_KEY = "another"
    with pytest.raises(fcm.NotConfigured, match="Enter it again"):
        fcm.configured_sender()


def test_the_test_message_goes_to_the_admins_own_phones(
    admin_client, admin_user, client, django_user_model, monkeypatch
):
    url = reverse("admin:core_sitesettings_push_test")
    SiteSettings(**VALUES).save()
    assert "No push service account key" in admin_client.post(url, follow=True).content.decode()

    sent = []

    class Sender:
        def send(self, token, message):
            sent.append(token)
            return fcm.Outcome(fcm.SENT)

    monkeypatch.setattr(fcm, "configured_sender", Sender)
    assert "None of your phones" in admin_client.post(url, follow=True).content.decode()
    other = django_user_model.objects.create_user("other@example.test", is_staff=True)
    for user, name in ((admin_user, "mine"), (other, "theirs")):
        AppDevice.objects.create(user=user, platform="ios", token_hash=name, push_token=name)
    assert "accepted" in admin_client.post(url, follow=True).content.decode()
    assert sent == ["mine"]

    client.force_login(other)  # staff without the permission for site settings
    assert client.post(url).status_code == 403
    assert admin_client.get(url).status_code == 405


def test_the_test_message_starts_no_phone_after_its_time_is_up(monkeypatch):
    """Ten phones at 15 seconds each on a service that hangs would outlast the web worker."""
    clock = [0.0]
    sent = []

    class Sender:
        def send(self, token, message):
            sent.append(token)
            clock[0] += trial.MANUAL_SECONDS + 1
            return fcm.Outcome(fcm.RETRY, "NO_CONNECTION")

    monkeypatch.setattr(fcm, "configured_sender", Sender)
    monkeypatch.setattr(trial, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    phones = [AppDevice(pk=n, platform="ios", push_token=f"tok{n}") for n in (1, 2, 3)]
    results = trial.send_test(phones)
    assert sent == ["tok1"]
    assert [taken for _line, taken in results] == [False] * 3
    assert "NO_CONNECTION" in results[0][0]
    assert all("not tried" in line for line, _taken in results[1:])
