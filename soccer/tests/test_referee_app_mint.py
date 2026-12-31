"""Referee-app hand-off: token mint page, fallback landing page and app-link manifests."""

import re
from datetime import timedelta
from urllib.parse import quote

import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import UserFactory
from core.views.join import draw_qr_svg
from soccer.models import Match, MatchCapabilityToken, Referee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _url(name, match):
    kwargs = {"slug": match.stage.league.tournament.slug, "number": match.number}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def _primary_button_href(body):
    for tag in re.findall(r"<a\b[^>]*>", body.partition("<main")[2]):
        if "btn-primary" in tag:
            found = re.search(r'href="([^"]+)"', tag)
            return found.group(1) if found else None
    return None


def facet_post_mints_token_and_renders_handoff(scorer_client, scorer, match):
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
    assert primary[len(prefix) :] == (
        quote(universal.group(2), safe="") + "?base_url=http%3A%2F%2Ftestserver"
    )
    assert re.search(r">\s*Open in browser instead", body)

    # The trailing slash avoids a CommonMiddleware 301 that would drop no-store.
    follow = scorer_client.get(universal.group(1))
    assert follow.status_code == 200
    assert follow["Cache-Control"] == "no-store"


def facet_the_app_link_names_every_server_but_the_official_one(
    scorer_client, match, settings, secure, host, query
):
    settings.ALLOWED_HOSTS = ["*"]
    url = _url("match_referee_app", match)
    resp = scorer_client.post(url, secure=secure, headers={"host": host})
    assert resp.status_code == 200
    body = resp.content.decode()
    primary = _primary_button_href(body)
    assert primary.partition("?")[2] == query
    # Cameras open only an https link; the page behind it has the same button.
    https_link = re.search(r'href="(https?://[^"]+/r/[^/"]+/)"', body).group(1)
    assert draw_qr_svg(https_link, title=f"QR code to open {match.code} in the app") in body
    landing = scorer_client.get(https_link, secure=secure, headers={"host": host})
    assert _primary_button_href(landing.content.decode()) == primary


def facet_non_scheduled_match_does_not_mint(scorer_client, match):
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    assert scorer_client.post(_url("match_referee_app", match)).status_code == 302
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def facet_get_is_not_allowed(scorer_client, match):
    assert scorer_client.get(_url("match_referee_app", match)).status_code == 405


def facet_button_only_on_scheduled_match_edit_page(scorer_client, match, status, shown):
    with unlogged_writes("test data: a match that is no longer scheduled"):
        Match.objects.filter(pk=match.pk).update(status=status)
    resp = scorer_client.get(_url("match_edit", match))
    assert resp.status_code == 200
    assert (_url("match_referee_app", match).encode() in resp.content) is shown


def facet_landing_page_sets_no_store_and_keeps_the_token_inside_the_app_link(client):
    resp = client.get("/r/a%22%3E%3Cb%3E%3Fc%3Dd/")
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    assert _primary_button_href(resp.content.decode()) == (
        f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/a%22%3E%3Cb%3E%3Fc%3Dd"
        "?base_url=http%3A%2F%2Ftestserver"
    )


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


def facet_minting_a_link_is_audited_without_the_secret(scorer_client, scorer, match):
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


def _linked_referee(match, user):
    """The referee add-on of ``user``, who is given the referee role (the results desk alone is
    no referee)."""
    from core.people.service import give_role, person_for, referee_role

    tournament = match.stage.league.tournament
    give_role(person_for(user, tournament), referee_role(tournament))
    return Referee.objects.get(tournament=tournament, person__user=user)


def facet_minting_adds_the_opening_referee_to_the_match(scorer_client, scorer, match):
    from soccer.models import MatchReferee

    ref = _linked_referee(match, scorer)
    match.scheduled_start = timezone.now()
    match.save()
    response = scorer_client.post(_url("match_referee_app", match))
    assert response.status_code == 200
    assert f"{ref} has no hours that cover this match." in response.content.decode()
    row = MatchReferee.objects.get(match=match)
    assert row.referee == ref
    assert row.role == MatchReferee.Role.MAIN
    from auditlog.models import LogEntry

    assert (
        LogEntry.objects.get_for_model(MatchReferee).filter(action=LogEntry.Action.CREATE).exists()
    )


def facet_minting_again_does_not_duplicate_the_assignment(scorer_client, scorer, match):
    from soccer.models import MatchReferee

    _linked_referee(match, scorer)
    scorer_client.post(_url("match_referee_app", match))
    scorer_client.post(_url("match_referee_app", match))
    assert MatchReferee.objects.filter(match=match).count() == 1


def facet_a_user_who_is_no_referee_is_not_assigned(client, match):
    """A soccer committee member enters results but is no referee."""
    from soccer.models import MatchReferee
    from tests.helpers import make_caller

    client.force_login(make_caller("soccer.committee", match.stage.league.tournament))
    assert client.post(_url("match_referee_app", match)).status_code == 200
    assert not MatchReferee.objects.exists()


def facet_a_conflicted_referee_is_added_and_flagged(scorer_client, scorer, match):
    from auditlog.models import LogEntry

    from soccer.models import MatchReferee
    from soccer.tests.factories import RefereeTeamConflictFactory

    ref = _linked_referee(match, scorer)
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)
    resp = scorer_client.post(_url("match_referee_app", match))
    assert resp.status_code == 200
    row = MatchReferee.objects.get()
    assert row.referee == ref
    assert b"flagged for the organizers" in resp.content
    entry = LogEntry.objects.filter(
        object_pk=str(row.pk), additional_data__opened_in_app=True
    ).get()
    # Recorded as a conflict, but not as one a host confirmed.
    assert entry.additional_data["conflict"]


def _own_referee(client, match):
    """A referee assigned to ``match``, signed in on ``client``, with no other role."""
    if match.scheduled_start is None:  # needed before a referee can be assigned
        match.scheduled_start = timezone.now()
        match.save()
    referee = RefereeFactory(tournament=match.stage.league.tournament, person__user=UserFactory())
    row = MatchRefereeFactory(match=match, referee=referee)
    client.force_login(row.referee.person.user)
    return row


def _live_token(client, location):
    """The token of an app link, checked with the result API as the app does."""
    raw = re.fullmatch(r"/r/([^/]+)/", location).group(1)
    url = reverse("soccer_api:match_detail")
    assert client.get(url, HTTP_AUTHORIZATION=f"Bearer {raw}").status_code == 200
    return raw


def test_open_link_gives_the_referee_the_same_token_until_it_is_no_use(client, match):
    row = _own_referee(client, match)
    url = _url("match_referee_app_open", match)

    schedule = client.get(
        reverse("tournament:my_matches", kwargs={"slug": match.stage.league.tournament.slug})
    )
    assert f'href="{url}"' in schedule.content.decode()
    assert not MatchCapabilityToken.objects.exists()  # looking at the list makes none

    first = client.get(url)
    assert (first.status_code, first["Cache-Control"]) == (302, "no-store")
    raw = _live_token(client, first["Location"])
    assert client.get(url)["Location"] == first["Location"]
    token = MatchCapabilityToken.objects.get()
    assert raw.split(".")[1] not in (token.selector, token.verifier_hash)

    # Not good for a whole match any more, carried a result, taken back, or not re-creatable.
    for change in (
        {"expires_at": timezone.now() + timedelta(minutes=30)},
        {"consumed_at": timezone.now()},
        {"revoked_at": timezone.now()},
        {"verifier_hash": MatchCapabilityToken.hash_secret("random, from before")},
    ):
        newest = MatchCapabilityToken.objects.latest("pk")
        MatchCapabilityToken.objects.filter(pk=newest.pk).update(**change)
        assert client.get(url).status_code == 302
        assert MatchCapabilityToken.objects.latest("pk").pk > newest.pk
    _live_token(client, first["Location"])  # an older link a phone holds still works

    # Another referee of the match gets a token of their own.
    count = MatchCapabilityToken.objects.count()
    other = _own_referee(client, match)
    client.get(url)
    assert MatchCapabilityToken.objects.count() == count + 1
    assert MatchCapabilityToken.objects.latest("pk").created_by == other.referee.person.user

    # The right is checked on every request.
    client.force_login(row.referee.person.user)
    with unlogged_writes("test data: a referee taken off the match"):
        row.delete()
    assert client.get(url).status_code == 403


def test_open_link_makes_no_token_for_a_stranger_or_a_match_that_is_over(
    client, scorer_client, match
):
    url = _url("match_referee_app_open", match)
    assert client.get(url).status_code == 403
    # The results desk is no referee of the match; it keeps the button on the match page.
    assert scorer_client.get(url).status_code == 403

    _own_referee(client, match)
    schedule = reverse("tournament:my_matches", kwargs={"slug": match.stage.league.tournament.slug})
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    assert url not in client.get(schedule).content.decode()
    assert client.get(url)["Location"] == schedule

    with unlogged_writes("test data: an archived tournament with a match still open"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.SCHEDULED)
        type(match.stage.league.tournament).objects.update(
            is_archived=True, archived_at=timezone.now()
        )
    assert url not in client.get(schedule).content.decode()
    assert client.get(url)["Location"] == schedule
    assert not MatchCapabilityToken.objects.exists()


@pytest.mark.django_db
def test_scenarios(request, scorer):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, scorer) as get:  # post_mints_token_and_renders_handoff
        facet_post_mints_token_and_renders_handoff(
            scorer_client=get("scorer_client"), scorer=scorer, match=get("match")
        )
    for p0 in cases(
        ("secure", "host", "query"),
        [
            (True, "scoreboard.junior.robocup.org", ""),
            (False, "192.168.1.20:8017", "base_url=http%3A%2F%2F192.168.1.20%3A8017"),
            (True, "test.example.org", "base_url=https%3A%2F%2Ftest.example.org"),
        ],
    ):
        with facet(request, scorer) as get:  # the_app_link_names_every_server_but_the_official_one
            facet_the_app_link_names_every_server_but_the_official_one(
                scorer_client=get("scorer_client"),
                match=get("match"),
                settings=get("settings"),
                **p0,
            )
    with facet(request, scorer) as get:  # non_scheduled_match_does_not_mint
        facet_non_scheduled_match_does_not_mint(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(request, scorer) as get:  # get_is_not_allowed
        facet_get_is_not_allowed(scorer_client=get("scorer_client"), match=get("match"))
    for p0 in cases(
        ("status", "shown"), [(Match.Status.SCHEDULED, True), (Match.Status.FORFEITED, False)]
    ):
        with facet(request, scorer) as get:  # button_only_on_scheduled_match_edit_page
            facet_button_only_on_scheduled_match_edit_page(
                scorer_client=get("scorer_client"), match=get("match"), **p0
            )
    with facet(request, scorer) as get:  # landing_page_keeps_the_token_inside_the_app_link
        facet_landing_page_sets_no_store_and_keeps_the_token_inside_the_app_link(
            client=get("client")
        )
    with facet(request, scorer) as get:  # minting_a_link_is_audited_without_the_secret
        facet_minting_a_link_is_audited_without_the_secret(
            scorer_client=get("scorer_client"), scorer=scorer, match=get("match")
        )
    with facet(request, scorer) as get:  # minting_adds_the_opening_referee_to_the_match
        facet_minting_adds_the_opening_referee_to_the_match(
            scorer_client=get("scorer_client"), scorer=scorer, match=get("match")
        )
    with facet(request, scorer) as get:  # minting_again_does_not_duplicate_the_assignment
        facet_minting_again_does_not_duplicate_the_assignment(
            scorer_client=get("scorer_client"), scorer=scorer, match=get("match")
        )
    with facet(request, scorer) as get:  # a_user_who_is_no_referee_is_not_assigned
        facet_a_user_who_is_no_referee_is_not_assigned(client=get("client"), match=get("match"))
    with facet(request, scorer) as get:  # a_conflicted_referee_is_added_and_flagged
        facet_a_conflicted_referee_is_added_and_flagged(
            scorer_client=get("scorer_client"), scorer=scorer, match=get("match")
        )
