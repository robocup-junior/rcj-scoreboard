# soccer/tests/test_referee_app_link.py
import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db


def test_landing_page_sets_no_store_and_does_not_echo_token(client):
    resp = client.get("/r/abc.def/")
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    assert b"abc.def" not in resp.content  # token never echoed into HTML


@override_settings(
    REFEREE_APP_ANDROID_PACKAGE="com.robocup.rcj_soccer",
    REFEREE_APP_ANDROID_SHA256_FINGERPRINTS=["AA:BB:CC"],
)
def test_assetlinks_json_shape(client):
    resp = client.get("/.well-known/assetlinks.json")
    assert resp.status_code == 200
    data = resp.json()
    assert data[0]["relation"] == ["delegate_permission/common.handle_all_urls"]
    assert data[0]["target"]["namespace"] == "android_app"
    assert data[0]["target"]["package_name"] == "com.robocup.rcj_soccer"
    assert data[0]["target"]["sha256_cert_fingerprints"] == ["AA:BB:CC"]


@override_settings(REFEREE_APP_IOS_APP_IDS=["TEAMID.com.example.app"])
def test_apple_app_site_association_shape(client):
    resp = client.get("/.well-known/apple-app-site-association")
    assert resp.status_code == 200
    data = resp.json()
    assert "applinks" in data
    assert data["applinks"]["apps"] == []
    details = data["applinks"]["details"]
    assert any(d["appID"] == "TEAMID.com.example.app" and d["paths"] == ["/r/*"] for d in details)
