"""Referee-app hand-off: token mint page, fallback landing page and app-link manifests."""

import re
from urllib.parse import quote

import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import reverse

from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _url(name, match):
    kwargs = {"slug": match.stage.league.tournament.slug, "code": match.code}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def _primary_button_href(body):
    for tag in re.findall(r"<a\b[^>]*>", body.partition("<main")[2]):
        if "btn-primary" in tag:
            found = re.search(r'href="([^"]+)"', tag)
            return found.group(1) if found else None
    return None


def test_post_mints_token_and_renders_handoff(editor_client, editor, match):
    resp = editor_client.post(_url("match_referee_app", match))
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    assert MatchCapabilityToken.objects.get(match=match).created_by_id == editor.pk
    body = resp.content.decode()

    # iOS ignores same-domain Universal Links, so the primary button is the custom scheme,
    # carrying the percent-encoded token of the https link.
    prefix = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/"
    primary = _primary_button_href(body)
    assert primary.startswith(prefix)
    universal = re.search(r'href="(https?://[^"]+/r/([^/"]+)/)"', body)
    assert universal, "absolute universal /r/<token>/ link missing"
    assert primary[len(prefix) :] == quote(universal.group(2), safe="")
    assert re.search(r">\s*Open in browser instead", body)

    # The trailing slash avoids a CommonMiddleware 301 that would drop no-store.
    follow = editor_client.get(universal.group(1))
    assert follow.status_code == 200
    assert follow["Cache-Control"] == "no-store"


def test_non_scheduled_match_does_not_mint(editor_client, match):
    Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    assert editor_client.post(_url("match_referee_app", match)).status_code == 302
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def test_get_is_not_allowed(editor_client, match):
    assert editor_client.get(_url("match_referee_app", match)).status_code == 405


def test_anonymous_cannot_mint(client, match):
    assert client.post(_url("match_referee_app", match)).status_code in (302, 403, 404)
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


@pytest.mark.parametrize(
    ("status", "shown"), [(Match.Status.SCHEDULED, True), (Match.Status.FORFEITED, False)]
)
def test_button_only_on_scheduled_match_edit_page(editor_client, match, status, shown):
    Match.objects.filter(pk=match.pk).update(status=status)
    resp = editor_client.get(_url("match_edit", match))
    assert resp.status_code == 200
    assert (_url("match_referee_app", match).encode() in resp.content) is shown


def test_landing_page_sets_no_store_and_does_not_echo_token(client):
    resp = client.get("/r/abc.def/")
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    assert b"abc.def" not in resp.content


@override_settings(
    REFEREE_APP_ANDROID_PACKAGE="com.robocup.rcj_soccer",
    REFEREE_APP_ANDROID_SHA256_FINGERPRINTS=["AA:BB:CC"],
)
def test_assetlinks_json_shape(client):
    assert client.get("/.well-known/assetlinks.json").json() == [
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": "com.robocup.rcj_soccer",
                "sha256_cert_fingerprints": ["AA:BB:CC"],
            },
        }
    ]


@override_settings(REFEREE_APP_IOS_APP_IDS=["TEAMID.com.example.app"])
def test_apple_app_site_association_shape(client):
    assert client.get("/.well-known/apple-app-site-association").json() == {
        "applinks": {
            "apps": [],
            "details": [{"appID": "TEAMID.com.example.app", "paths": ["/r/*"]}],
        }
    }
