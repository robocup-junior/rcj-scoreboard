"""Outgoing mails: the one page for what will go out and what went out (P-N11)."""

import datetime as dt
import json

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.mail.models import Mailing
from core.models import NotifiedItemState, OutboundEmail
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.notification_held_helpers import hold_a_change
from core.tests.notification_held_helpers import world as world
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def html(w, **params):
    return w.client.get(w.url, params).content.decode()


def stored(w, **kw):
    defaults = dict(
        tournament=w.tournament,
        to_email="x@example.test",
        subject="A subject",
        kind="reminder",
        status="queued",
        send_after=w.now + dt.timedelta(hours=1),
    )
    return OutboundEmail.objects.create(**{**defaults, **kw})


def a_draft(world, **kw):
    defaults = dict(
        tournament=world.tournament,
        subject="Poster reminder",
        html_body="<p>Hello</p>",
        plain_body="Hello",
        fixed=True,
        fixed_recipients=[{"email": "a@example.test", "team_id": world.home.pk}],
        status="draft",
        created_by=world.host,
    )
    return Mailing.objects.create(**{**defaults, **kw})


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()


def test_the_host_acts_on_waiting_rows_held_changes_and_scheduled_mailings(world):
    """Every row action of the page in one world; each asks first and changes nothing on the GET."""
    from django.conf import settings

    # rewrite links to this server on waiting rows (mail that went out is history)
    old = settings.MAIL_TEST_BASE_URL
    waiting = stored(
        world,
        kind="compose",
        html_body=f'<a href="{old}/t/x/">open</a>',
        plain_body=f"{old}/t/x/",
        click_map={"k": f"{old}/t/x/"},
    )
    sent = stored(world, status="sent", html_body=f'<a href="{old}/y/">y</a>')
    confirm = world.client.get(world.act, {"row": "all", "do": "rewrite_links"}).content.decode()
    assert "1 waiting message" in confirm and old in confirm
    waiting.refresh_from_db()
    assert old in waiting.html_body  # asking changes nothing
    world.client.post(world.act, {"row": "all", "do": "rewrite_links"})
    waiting.refresh_from_db()
    sent.refresh_from_db()
    assert old not in waiting.html_body and "http://testserver/t/x/" in waiting.html_body
    assert waiting.click_map["k"] == "http://testserver/t/x/"
    assert old in sent.html_body
    assert LogEntry.objects.filter(object_pk=str(waiting.pk), actor=world.host).exists()

    # don't send: asks first, drops with an audit entry
    row = stored(world, to_email="drop@example.test", subject="Poster reminder")
    key = f"mail-{row.pk}"
    page = world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    assert "outgoing-confirm" in page and "not sent" in page and "Poster reminder" in page
    row.refresh_from_db()
    assert row.status == "queued"  # asking changes nothing
    assert world.client.post(world.act, {"row": key, "do": "dont_send"}).status_code == 302
    row.refresh_from_db()
    assert row.status == "dropped" and world.host.email in row.reason
    entry = LogEntry.objects.filter(object_pk=str(row.pk), actor=world.host).latest("pk")
    assert entry.changes["status"] == ["queued", "dropped"]
    assert "dropped" in html(world, status="dropped")

    # send now: moves the row to now
    row = stored(world, to_email="now@example.test")
    key = f"mail-{row.pk}"
    got = world.client.get(world.act, {"row": key, "do": "send_now"}).content.decode()
    assert "instead of" in got
    world.client.post(world.act, {"row": key, "do": "send_now"})
    row.refresh_from_db()
    assert row.status == "queued" and row.send_after <= timezone.now()

    # a scheduled mailing is one row; don't send holds it back as a draft, and the count shows
    mailing = a_draft(
        world,
        subject="Zebra document notice",
        status="scheduled",
        send_at=world.now + dt.timedelta(hours=3),
    )
    page = html(world)
    assert "Zebra document notice" in page and "1 recipient (fixed)" in page and "scheduled" in page
    key = f"mailing-{mailing.pk}"
    confirm = world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    assert "Hold back" in confirm and "goes to Drafts and is not sent" in confirm
    world.client.post(world.act, {"row": key, "do": "dont_send"})
    mailing.refresh_from_db()
    assert mailing.status == "draft"
    assert "Zebra document notice" not in html(world)
    drafts = reverse("tournament:mail_drafts", kwargs={"slug": world.tournament.slug})
    assert "Zebra document notice" in world.client.get(drafts).content.decode()

    # a held change: shows when it is collected until; don't send drops it and baselines the
    # items; send now queues it at once
    hold_a_change(world)
    page = html(world)
    assert "queued &middot; collecting changes until" in page.replace("·", "&middot;")
    assert "h1@example.test" in page and "Schedule changes for" in page
    key = "held-h1@example.test"
    got = world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    assert "never told" in got
    world.client.post(world.act, {"row": key, "do": "dont_send"})
    dropped = OutboundEmail.objects.get(to_email="h1@example.test", kind="change")
    assert dropped.status == "dropped"
    assert not NotifiedItemState.objects.filter(
        email="h1@example.test", pending_since__isnull=False
    ).exists()
    page = html(world)
    assert "held-h1%40example.test" not in page and "held-h2%40example.test" in page
    with override_settings(PUBLIC_BASE_URL="https://x.example.test"):
        world.client.post(world.act, {"row": "held-h2@example.test", "do": "send_now"})
    row = OutboundEmail.objects.get(to_email="h2@example.test", kind="change")
    assert row.status == "queued" and row.send_after <= timezone.now()


def test_a_committee_and_a_viewer_see_and_do_less_than_the_host(client, world):
    """One world and three logins: each check needs the page of its own role."""
    # the old log addresses redirect, mapping the old ``kind`` filter to ``type``
    slug = world.tournament.slug
    for name in ("mail_sent_log", "notification_log"):
        url = reverse(f"tournament:{name}", kwargs={"slug": slug})
        response = client.get(url + "?q=abc")
        assert response.status_code == 302 and response["Location"] == world.url + "?q=abc"
    url = reverse("tournament:mail_sent_log", kwargs={"slug": slug})
    response = client.get(url + "?kind=reminder&kind=change&q=abc")
    assert response["Location"] == world.url + "?q=abc&type=reminder&type=change"
    response = client.get(url + "?type=reminder&kind=change")
    assert response["Location"] == world.url + "?type=reminder&type=change"
    assert "kind" not in client.get(url + "?kind=reminder")["Location"]

    # a committee cannot see or act on another sport's row
    rescue = LeagueFactory(tournament=world.tournament, abbrev="RL", league_type="rescue")
    team = TeamFactory(league=rescue)
    row = stored(world, to_email="r@example.test", team=team, sport="rescue")
    row.teams.add(team)
    client.force_login(make_caller("soccer.committee", world.tournament))
    assert "r@example.test" not in html(world)
    client.post(world.act, {"row": f"mail-{row.pk}", "do": "dont_send"})
    row.refresh_from_db()
    assert row.status == "queued"

    # the league filter takes a sport only from this tournament's leagues: another tournament's
    # soccer league does not bring up this one's referee mail
    stored(world, to_email="ref@example.test", for_referee=True, sport="soccer")
    assert "ref@example.test" in html(world, league=world.league.pk)
    assert "ref@example.test" not in html(world, league=LeagueFactory(league_type="soccer").pk)

    # a committee sees and deletes only its own drafts
    mine = a_draft(world, subject="Mine", created_by=None)
    committee = make_caller("soccer.committee", world.tournament)
    own = a_draft(world, subject="Own", created_by=committee)
    client.force_login(committee)
    drafts = reverse("tournament:mail_drafts", kwargs={"slug": slug})
    page = client.get(drafts).content.decode()
    assert "Own" in page and "Mine" not in page
    client.post(
        reverse("tournament:mail_draft_delete", kwargs={"slug": slug, "pk": mine.pk}),
    )
    assert Mailing.objects.filter(pk=mine.pk).exists()
    client.post(reverse("tournament:mail_draft_delete", kwargs={"slug": slug, "pk": own.pk}))
    assert not Mailing.objects.filter(pk=own.pk).exists()

    # a viewer is refused
    client.force_login(make_caller("viewer", world.tournament))
    assert client.get(world.url).status_code == 404
    assert client.get(world.act).status_code == 404


def test_the_drafts_page_opens_and_deletes_a_draft(world):
    draft = a_draft(world)
    slug = world.tournament.slug
    page = world.client.get(reverse("tournament:mail_drafts", kwargs={"slug": slug})).content
    page = page.decode()
    assert "Poster reminder" in page and "1 recipient (fixed)" in page
    assert world.host.email in page
    assert f"?draft={draft.pk}" in page and f"mail/drafts/{draft.pk}/delete/" in page

    compose = reverse("tournament:mail_compose", kwargs={"slug": slug})
    response = world.client.get(compose, {"draft": draft.pk})
    assert response.context["form"].initial["subject"] == "Poster reminder"
    sections = json.loads(response.context["rule_json"])["audience"]["sections"]
    assert sections[0]["kind"] == "teams" and sections[0]["teams"] == [world.home.pk]

    url = reverse("tournament:mail_draft_delete", kwargs={"slug": slug, "pk": draft.pk})
    page = world.client.get(url).content.decode()
    assert "draft-delete-confirm" in page and "Delete the draft" in page and "never sent" in page
    assert Mailing.objects.filter(pk=draft.pk).exists()  # asking deletes nothing
    assert world.client.post(url).status_code == 302
    assert not Mailing.objects.filter(pk=draft.pk).exists()
    assert LogEntry.objects.filter(object_pk=str(draft.pk), action=2).exists()
