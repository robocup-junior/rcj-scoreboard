# soccer/tests/test_referee_app_mint.py
import re
from urllib.parse import quote

import pytest
from django.conf import settings
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _setup():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return tournament, match, editor


def _url(tournament, match):
    return reverse("soccer:match_referee_app", kwargs={"slug": tournament.slug, "code": match.code})


def _edit_url(tournament, match):
    return reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})


def test_post_mints_token_and_returns_app_link(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    token = MatchCapabilityToken.objects.get(match=match)
    assert token.created_by_id == editor.pk
    assert b"/r/" in resp.content


def test_non_scheduled_match_does_not_mint(client):
    tournament, match, editor = _setup()
    # QuerySet.update bypasses the state machine to force a terminal-for-this-
    # endpoint status without running the full result-entry flow.
    Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    assert resp.status_code == 302
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def test_get_is_not_allowed(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.get(_url(tournament, match))
    assert resp.status_code == 405


def test_anonymous_cannot_mint(client):
    tournament, match, _ = _setup()
    resp = client.post(_url(tournament, match))
    assert resp.status_code in (302, 403, 404)
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def test_button_renders_on_scheduled_match_edit_page(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.get(_edit_url(tournament, match))
    assert resp.status_code == 200
    assert _url(tournament, match).encode() in resp.content


def test_button_hidden_on_non_scheduled_match_edit_page(client):
    tournament, match, editor = _setup()
    Match.objects.filter(pk=match.pk).update(status=Match.Status.FORFEITED)
    client.force_login(editor)
    resp = client.get(_edit_url(tournament, match))
    assert resp.status_code == 200
    assert _url(tournament, match).encode() not in resp.content


def _primary_button_href(body):
    """href of the primary 'Open referee app' anchor (the btn-primary button).

    Locate the anchor by its class then read its href, so a benign template
    attribute reorder (class before href) or an added class doesn't silently
    break the assertion.
    """
    for tag in re.findall(r"<a\b[^>]*>", body):
        if "btn-primary" in tag:
            m = re.search(r'href="([^"]+)"', tag)
            return m.group(1) if m else None
    return None


def test_handoff_primary_button_uses_custom_scheme_deeplink(client):
    # iOS suppresses Universal Links tapped from a page on the same domain, so
    # the PRIMARY button specifically must use the custom scheme (exempt from the
    # same-domain rule) rather than the https universal link — assert the primary
    # anchor's href, not just that a custom-scheme link exists somewhere.
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    assert resp.status_code == 200

    body = resp.content.decode()
    # Read the scheme from settings so the assertion tracks the configured value
    # (REFEREE_APP_DEEPLINK_SCHEME), not a hardcoded literal.
    prefix = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/"
    href = _primary_button_href(body)
    assert href, "primary 'Open referee app' button not found"
    assert href.startswith(prefix), f"primary button is not the deep link: {href}"
    assert not href.startswith("http"), "primary button regressed to the https universal link"

    # The token in the deep link must be the same one carried by the https link,
    # percent-encoded into the single path segment so it round-trips through the
    # app's Uri.decodeComponent(pathSegments.first).
    encoded_token = href[len(prefix) :]
    https = re.search(r"/r/([^/\"\s]+)/", body)
    assert https, "https landing link missing from handoff page"
    raw_token = https.group(1)
    assert encoded_token == quote(raw_token, safe="")


def test_handoff_keeps_universal_link_as_secondary_fallback(client):
    # The https universal link stays on the page as the secondary "open in
    # browser instead" fallback — distinct from the primary deep-link button.
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    body = resp.content.decode()

    primary = _primary_button_href(body)
    secondary = re.search(r">\s*Open in browser instead", body)
    assert secondary, "secondary 'open in browser' link missing"
    # The absolute /r/<token>/ universal link is present and is NOT the primary
    # button's href (host-agnostic: production serves it over https, tests http).
    universal = re.search(r'href="(https?://[^"]+/r/[^"]+/)"', body)
    assert universal, "absolute universal /r/ link missing"
    assert universal.group(1) != primary


def test_app_link_has_trailing_slash_and_no_redirect(client):
    # The minted App Link must match the r/<token>/ route exactly. Without the
    # trailing slash, opening it triggers a CommonMiddleware 301 whose redirect
    # lacks the no-store/no-referrer headers and logs the token.
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    # Target the absolute universal link specifically — the page also carries a
    # rcjrefmate://r/<token> deep link (intentionally without a trailing slash),
    # so an unanchored /r/ search would match the wrong one.
    m = re.search(rb'https?://[^"\s]+/r/[^"\s]+', resp.content)
    assert m, "no universal /r/ link found in handoff page"
    link = m.group(0).decode()
    assert link.endswith("/"), f"app link missing trailing slash: {link}"
    follow = client.get(link)
    assert follow.status_code == 200  # 200 not 301 -> headers applied directly
    assert follow["Cache-Control"] == "no-store"
