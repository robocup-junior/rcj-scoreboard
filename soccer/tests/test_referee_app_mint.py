"""Referee-app hand-off: token mint page, fallback landing page and app-link manifests."""

import re
from urllib.parse import quote

import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import reverse

from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes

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


def test_post_mints_token_and_renders_handoff(scorer_client, scorer, match):
    resp = scorer_client.post(_url("match_referee_app", match))
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    assert MatchCapabilityToken.objects.get(match=match).created_by_id == scorer.pk
    body = resp.content.decode()

    # iOS ignores same-domain Universal Links, so the primary button is the custom scheme,
    # carrying the percent-encoded token of the https link.
    prefix = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/"
    primary = _primary_button_href(body)
    assert primary.startswith(prefix)
    universal = re.search(r'href="(https?://[^"]+/r/([^/"]+)/)"', body)
    assert universal, "absolute universal /r/<token>/ link missing"
    token, _, query = primary[len(prefix) :].partition("?")
    assert token == quote(universal.group(2), safe="")
    # The server address travels with the token: here the test client's host.
    assert query == f"base_url={quote('http://testserver', safe='')}"
    assert re.search(r">\s*Open in browser instead", body)

    # The trailing slash avoids a CommonMiddleware 301 that would drop no-store.
    follow = scorer_client.get(universal.group(1))
    assert follow.status_code == 200
    assert follow["Cache-Control"] == "no-store"


def test_non_scheduled_match_does_not_mint(scorer_client, match):
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    assert scorer_client.post(_url("match_referee_app", match)).status_code == 302
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def test_get_is_not_allowed(scorer_client, match):
    assert scorer_client.get(_url("match_referee_app", match)).status_code == 405


@pytest.mark.parametrize(
    ("status", "shown"), [(Match.Status.SCHEDULED, True), (Match.Status.FORFEITED, False)]
)
def test_button_only_on_scheduled_match_edit_page(scorer_client, match, status, shown):
    with unlogged_writes("test data: a match that is no longer scheduled"):
        Match.objects.filter(pk=match.pk).update(status=status)
    resp = scorer_client.get(_url("match_edit", match))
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


def test_minting_a_link_is_audited_without_the_secret(scorer_client, scorer, match):
    from auditlog.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    resp = scorer_client.post(_url("match_referee_app", match))
    token = MatchCapabilityToken.objects.get(match=match)
    entry = LogEntry.objects.get(
        content_type=ContentType.objects.get_for_model(MatchCapabilityToken),
        object_pk=str(token.pk),
    )
    assert (entry.action, entry.actor_id) == (LogEntry.Action.CREATE, scorer.pk)
    assert entry.additional_data["tournament_id"] == match.stage.league.tournament_id
    assert set(entry.changes_dict) == {"match", "expires_at"}
    raw = re.search(r"/r/([^/\"]+)/", resp.content.decode()).group(1)
    stored = f"{entry.changes} {entry.additional_data} {entry.object_repr}"
    for secret in (raw, raw.split(".")[1], token.selector, token.verifier_hash):
        assert secret not in stored


def test_deeplink_and_link_use_public_base_url_when_set(scorer_client, match, settings):
    settings.PUBLIC_BASE_URL = "https://scores.example.org"
    body = scorer_client.post(_url("match_referee_app", match)).content.decode()

    primary = _primary_button_href(body)
    assert primary.endswith("?base_url=https%3A%2F%2Fscores.example.org")
    assert re.search(r'href="https://scores\.example\.org/r/[^/"]+/"', body)
    assert "testserver" not in primary


def test_deeplink_base_url_keeps_the_request_port(scorer_client, match, settings):
    settings.PUBLIC_BASE_URL = ""
    settings.ALLOWED_HOSTS = ["192.168.1.5"]
    body = scorer_client.post(
        _url("match_referee_app", match), HTTP_HOST="192.168.1.5:8000"
    ).content.decode()

    assert _primary_button_href(body).endswith("?base_url=http%3A%2F%2F192.168.1.5%3A8000")
