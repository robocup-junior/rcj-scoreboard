# soccer/tests/test_referee_app_link.py
import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db


def test_landing_page_sets_no_store_and_does_not_echo_token(client):
    resp = client.get("/r/abc.def/")
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert b"abc.def" not in resp.content  # token never echoed into HTML


@override_settings(
    REFEREE_APP_ANDROID_PACKAGE="com.robocup.rcj_soccer",
    REFEREE_APP_ANDROID_SHA256_FINGERPRINTS=["AA:BB:CC"],
)
def test_assetlinks_json_shape(client):
    resp = client.get("/.well-known/assetlinks.json")
    assert resp.status_code == 200
    data = resp.json()
    assert data[0]["target"]["package_name"] == "com.robocup.rcj_soccer"
    assert data[0]["target"]["sha256_cert_fingerprints"] == ["AA:BB:CC"]
