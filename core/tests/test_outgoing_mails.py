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
from core.models import NotificationSettings, NotifiedItemState, OutboundEmail, TeamFollow
from core.notifications.archive import drop_queued_mail, forget_followers
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.notification_held_helpers import hold_a_change
from core.tests.notification_held_helpers import world as world
from core.tests.notification_planner_helpers import raw
from soccer.models import Match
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


def test_both_halves_render_with_a_now_divider(world):
    stored(world, subject="Coming", to_email="c@example.test")
    stored(
        world,
        subject="Gone",
        to_email="g@example.test",
        status="sent",
        send_after=None,
        sent_at=world.now,
    )
    page = html(world)
    assert 'id="now-divider"' in page
    assert page.index("Coming") < page.index('id="now-divider"') < page.index("Gone")


def test_a_held_change_shows_when_it_is_collected_until(world):
    hold_a_change(world)
    page = html(world)
    assert "queued &middot; collecting changes until" in page.replace("·", "&middot;")
    assert "h1@example.test" in page and "Schedule changes for" in page


def test_a_future_reminder_row_groups_its_addresses(world):
    page = html(world)
    assert "2 addresses" in page and "reminder 15 min before" in page
    assert "h1@example.test" in page and "h2@example.test" in page


def test_the_reminder_horizon_is_seven_days_with_show_all(world):
    raw(Match.objects.filter(pk=world.match.pk)).update(
        scheduled_start=world.now + dt.timedelta(days=20)
    )
    assert "reminder 15 min before" not in html(world)
    assert "reminder 15 min before" in html(world, horizon="all")


def test_the_league_filter_works_for_team_mail_and_planned_reminders(world):
    other = LeagueFactory(tournament=world.tournament, abbrev="XX", league_type="soccer")
    mail = stored(world, to_email="own@example.test", team=world.home)
    mail.teams.add(world.home)
    assert "own@example.test" in html(world, league=world.league.pk)
    assert "own@example.test" not in html(world, league=other.pk)
    assert "reminder 15 min before" in html(world, league=world.league.pk)
    assert "reminder 15 min before" not in html(world, league=other.pk)


def test_the_league_filter_finds_referee_mail_through_the_sport(world):
    stored(world, to_email="ref@example.test", for_referee=True, sport="soccer")
    rescue = LeagueFactory(tournament=world.tournament, abbrev="RL", league_type="rescue")
    assert "ref@example.test" in html(world, league=world.league.pk)
    assert "ref@example.test" not in html(world, league=rescue.pk)


def test_filters_take_several_values_and_mail_type_and_status_narrow(world):
    stored(world, to_email="a@example.test", kind="reminder")
    stored(world, to_email="b@example.test", kind="change")
    both = html(world, type=["reminder", "change"])
    assert "a@example.test" in both and "b@example.test" in both
    only = html(world, type="change")
    assert "b@example.test" in only and "a@example.test" not in only
    assert "a@example.test" not in html(world, status="sent")


def test_day_and_search_filters(world):
    stored(world, to_email="find-me@example.test")
    assert "find-me@example.test" in html(world, q="find-me")
    assert "find-me@example.test" not in html(world, q="nobody")
    tomorrow = (world.now + dt.timedelta(days=5)).date().isoformat()
    assert "find-me@example.test" not in html(world, day=tomorrow)


def test_dont_send_asks_first_then_drops_the_row_with_an_audit_entry(world):
    row = stored(world, to_email="drop@example.test", subject="Poster reminder")
    key = f"mail-{row.pk}"
    page = world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    assert "outgoing-confirm" in page and "not sent" in page and "Poster reminder" in page
    row.refresh_from_db()
    assert row.status == "queued"  # asking changes nothing
    response = world.client.post(world.act, {"row": key, "do": "dont_send"})
    assert response.status_code == 302
    row.refresh_from_db()
    assert row.status == "dropped" and world.host.email in row.reason
    entry = LogEntry.objects.filter(object_pk=str(row.pk), actor=world.host).latest("pk")
    assert entry.changes["status"] == ["queued", "dropped"]
    assert "dropped" in html(world, status="dropped")


def test_send_now_moves_the_row_to_now(world):
    row = stored(world, to_email="now@example.test")
    key = f"mail-{row.pk}"
    assert (
        "instead of" in world.client.get(world.act, {"row": key, "do": "send_now"}).content.decode()
    )
    world.client.post(world.act, {"row": key, "do": "send_now"})
    row.refresh_from_db()
    assert row.status == "queued" and row.send_after <= timezone.now()


def test_dont_send_on_a_held_change_drops_it_and_baselines_the_items(world):
    hold_a_change(world)
    key = "held-h1@example.test"
    assert (
        "never told"
        in world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    )
    world.client.post(world.act, {"row": key, "do": "dont_send"})
    dropped = OutboundEmail.objects.get(to_email="h1@example.test", kind="change")
    assert dropped.status == "dropped"
    assert not NotifiedItemState.objects.filter(
        email="h1@example.test", pending_since__isnull=False
    ).exists()
    page = html(world)
    assert "held-h1%40example.test" not in page and "held-h2%40example.test" in page


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_send_now_on_a_held_change_queues_it_at_once(world):
    hold_a_change(world)
    world.client.post(world.act, {"row": "held-h1@example.test", "do": "send_now"})
    row = OutboundEmail.objects.get(to_email="h1@example.test", kind="change")
    assert row.status == "queued" and row.send_after <= timezone.now()


def test_a_scheduled_mailing_is_one_row_and_dont_send_makes_it_a_draft(world):
    mailing = Mailing.objects.create(
        tournament=world.tournament,
        subject="Zebra document notice",
        fixed=True,
        fixed_recipients=[{"email": "a@example.test", "team_id": world.home.pk}],
        send_at=world.now + dt.timedelta(hours=3),
        status="scheduled",
    )
    page = html(world)
    assert "Zebra document notice" in page and "1 recipient (fixed)" in page and "scheduled" in page
    key = f"mailing-{mailing.pk}"
    confirm = world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    assert "goes to Drafts" in confirm
    world.client.post(world.act, {"row": key, "do": "dont_send"})
    mailing.refresh_from_db()
    assert mailing.status == "draft"
    assert "Zebra document notice" not in html(world)


def test_a_committee_cannot_act_on_another_sports_row(client, world):
    rescue = LeagueFactory(tournament=world.tournament, abbrev="RL", league_type="rescue")
    team = TeamFactory(league=rescue)
    row = stored(world, to_email="r@example.test", team=team, sport="rescue")
    row.teams.add(team)
    client.force_login(make_caller("soccer.committee", world.tournament))
    assert "r@example.test" not in html(world)
    client.post(world.act, {"row": f"mail-{row.pk}", "do": "dont_send"})
    row.refresh_from_db()
    assert row.status == "queued"


def test_a_viewer_is_refused_and_the_old_addresses_redirect(client, world):
    slug = world.tournament.slug
    for name in ("mail_sent_log", "notification_log"):
        url = reverse(f"tournament:{name}", kwargs={"slug": slug})
        response = client.get(url + "?q=abc")
        assert response.status_code == 302 and response["Location"] == world.url + "?q=abc"
    client.force_login(make_caller("viewer", world.tournament))
    assert client.get(world.url).status_code == 404
    assert client.get(world.act).status_code == 404
    assert UserFactory  # (factory import kept for readability of the module)


@override_settings(MAIL_TEST_MODE=True)
def test_the_test_mode_banner(world):
    assert "test-mode-banner" in html(world)


def test_a_composed_mail_queued_for_later_is_listed(world):
    stored(world, kind="compose", to_email="c@example.test", subject="Zebra notice")
    assert "Zebra notice" in html(world)
    assert "Zebra notice" not in html(world, type="reminder")


def test_a_row_with_two_mail_types_is_found_by_either_filter(world):
    row = stored(world, to_email="both@example.test", kind="reminder", types=["reminder", "change"])
    assert row.kind == "reminder"
    assert "both@example.test" in html(world, type="change")
    assert "both@example.test" in html(world, type="reminder")
    assert "both@example.test" not in html(world, type="welcome")


def test_a_row_without_types_gets_its_kind_as_the_first_type(world):
    row = stored(world, to_email="one@example.test", kind="welcome")
    row.refresh_from_db()
    assert row.types == ["welcome"]
    assert "one@example.test" in html(world, type="welcome")
    assert OutboundEmail.objects.filter(types__has_tag="welcome", pk=row.pk).exists()
    assert not OutboundEmail.objects.filter(types__has_tag="welc", pk=row.pk).exists()


def test_a_reminder_that_also_tells_about_a_change_has_both_types(world):
    plan_tournament(world.tournament, world.now - dt.timedelta(hours=1))
    raw(Match.objects.filter(pk=world.match.pk)).update(
        scheduled_start=world.now + dt.timedelta(minutes=70)
    )
    plan_tournament(world.tournament, world.now - dt.timedelta(minutes=50))
    plan_tournament(world.tournament, world.now + dt.timedelta(minutes=56))
    row = OutboundEmail.objects.filter(kind="reminder", to_email="h1@example.test").first()
    assert row is not None and row.types == ["reminder", "change"]


def test_rewrite_links_to_this_server_on_waiting_rows_after_the_confirmation(world):
    from django.conf import settings

    old = settings.MAIL_TEST_BASE_URL
    row = stored(
        world,
        kind="compose",
        html_body=f'<a href="{old}/t/x/">open</a>',
        plain_body=f"{old}/t/x/",
        click_map={"k": f"{old}/t/x/"},
    )
    sent = stored(world, status="sent", html_body=f'<a href="{old}/y/">y</a>')
    page = html(world)
    assert "Rewrite links to this server" not in page  # button moved to the backlog (RUL-26)
    confirm = world.client.get(world.act, {"row": "all", "do": "rewrite_links"}).content.decode()
    assert "1 waiting message" in confirm and old in confirm
    row.refresh_from_db()
    assert old in row.html_body  # asking changes nothing
    world.client.post(world.act, {"row": "all", "do": "rewrite_links"})
    row.refresh_from_db()
    sent.refresh_from_db()
    assert old not in row.html_body and "http://testserver/t/x/" in row.html_body
    assert row.click_map["k"] == "http://testserver/t/x/"
    assert old in sent.html_body  # mail that went out is history
    assert LogEntry.objects.filter(object_pk=str(row.pk), actor=world.host).exists()


@override_settings(MAIL_TEST_MODE=True)
def test_the_test_mode_strip_has_the_rewrite_button_for_those_who_may_send_mail(world):
    page = world.client.get(
        reverse("tournament:dashboard", kwargs={"slug": world.tournament.slug})
    ).content.decode()
    assert "rewrite-links-strip" not in page  # button moved to the backlog (RUL-26)


# --- Drafts (P-N12b) -----------------------------------------------------------------------------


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


def test_the_drafts_page_lists_who_saved_what_with_open_and_delete(world):
    draft = a_draft(world)
    url = reverse("tournament:mail_drafts", kwargs={"slug": world.tournament.slug})
    page = world.client.get(url).content.decode()
    assert "Poster reminder" in page and "1 recipient (fixed)" in page
    assert world.host.email in page
    assert f"?draft={draft.pk}" in page and f"mail/drafts/{draft.pk}/delete/" in page


def test_open_puts_the_draft_back_in_the_editor(world):
    draft = a_draft(world)
    compose = reverse("tournament:mail_compose", kwargs={"slug": world.tournament.slug})
    response = world.client.get(compose, {"draft": draft.pk})
    assert response.context["form"].initial["subject"] == "Poster reminder"
    sections = json.loads(response.context["rule_json"])["audience"]["sections"]
    assert sections[0]["kind"] == "teams" and sections[0]["teams"] == [world.home.pk]


def test_delete_asks_in_red_first_and_the_draft_is_gone_after(world):
    draft = a_draft(world)
    url = reverse(
        "tournament:mail_draft_delete", kwargs={"slug": world.tournament.slug, "pk": draft.pk}
    )
    page = world.client.get(url).content.decode()
    assert "draft-delete-confirm" in page and "Delete the draft" in page and "never sent" in page
    assert Mailing.objects.filter(pk=draft.pk).exists()  # asking deletes nothing
    assert world.client.post(url).status_code == 302
    assert not Mailing.objects.filter(pk=draft.pk).exists()
    assert LogEntry.objects.filter(object_pk=str(draft.pk), action=2).exists()


def test_a_scheduled_mailing_held_back_lands_in_drafts_and_the_count_shows(world):
    mailing = a_draft(world, status="scheduled", send_at=world.now + dt.timedelta(hours=2))
    key = f"mailing-{mailing.pk}"
    confirm = world.client.get(world.act, {"row": key, "do": "dont_send"}).content.decode()
    assert "Hold back" in confirm and "goes to Drafts and is not sent" in confirm
    world.client.post(world.act, {"row": key, "do": "dont_send"})
    drafts = reverse("tournament:mail_drafts", kwargs={"slug": world.tournament.slug})
    assert "Poster reminder" in world.client.get(drafts).content.decode()
    dashboard = reverse("tournament:dashboard", kwargs={"slug": world.tournament.slug})
    side = world.client.get(dashboard).content.decode()
    assert "Drafts (1)" in side and "Send a message" in side and "Outgoing messages" in side
    assert "Notification settings" in side


def test_a_committee_sees_and_deletes_only_its_own_drafts(client, world):
    mine = a_draft(world, subject="Mine", created_by=None)
    committee = make_caller("soccer.committee", world.tournament)
    own = a_draft(world, subject="Own", created_by=committee)
    client.force_login(committee)
    url = reverse("tournament:mail_drafts", kwargs={"slug": world.tournament.slug})
    page = client.get(url).content.decode()
    assert "Own" in page and "Mine" not in page
    delete = reverse(
        "tournament:mail_draft_delete", kwargs={"slug": world.tournament.slug, "pk": mine.pk}
    )
    client.post(delete)
    assert Mailing.objects.filter(pk=mine.pk).exists()
    client.post(
        reverse(
            "tournament:mail_draft_delete", kwargs={"slug": world.tournament.slug, "pk": own.pk}
        )
    )
    assert not Mailing.objects.filter(pk=own.pk).exists()


def test_each_filter_takes_several_values(world):
    stored(world, kind="reminder", to_email="r@example.test")
    stored(world, kind="change", to_email="c@example.test")
    stored(world, kind="compose", to_email="m@example.test")
    page = world.client.get(world.url + "?type=reminder&type=change").content.decode()
    assert "r@example.test" in page and "c@example.test" in page
    assert "m@example.test" not in page
    stored(world, status="error", to_email="f@example.test", send_after=None)
    page = world.client.get(world.url + "?status=error&status=sent").content.decode()
    assert "f@example.test" in page and "r@example.test" not in page
    other = TeamFactory(league=world.league, name="Other FC")
    page = world.client.get(f"{world.url}?team={world.home.pk}&team={other.pk}").content.decode()
    assert page.count("checked") >= 2


def test_the_old_log_kind_is_mapped_to_type(client, world):
    url = reverse("tournament:mail_sent_log", kwargs={"slug": world.tournament.slug})
    response = client.get(url + "?kind=reminder&kind=change&q=abc")
    assert response.status_code == 302
    assert response["Location"] == world.url + "?q=abc&type=reminder&type=change"
    response = client.get(url + "?type=reminder&kind=change")
    assert response["Location"] == world.url + "?type=reminder&type=change"
    assert "kind" not in client.get(url + "?kind=reminder")["Location"]


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()


def _detail(world, delivery):
    return reverse(
        "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": delivery.pk}
    )


def test_committee_keeps_the_dropped_record_of_an_in_scope_held_change(world):
    LeagueFactory(tournament=world.tournament, league_type="rescue")
    hold_a_change(world)
    world.client.force_login(make_caller("soccer.committee", world.tournament))
    key = "held-h1@example.test"
    before = world.client.get(world.url)
    assert key in {row.key for row in before.context["future"]}

    response = world.client.post(world.act, {"row": key, "do": "dont_send"})

    assert response.status_code == 302
    dropped = OutboundEmail.objects.get(to_email="h1@example.test", kind="change")
    assert dropped.status == "dropped"
    assert not NotifiedItemState.objects.filter(
        email="h1@example.test", pending_since__isnull=False
    ).exists()
    lookup = reverse("tournament:notification_lookup", kwargs={"slug": world.tournament.slug})
    for role in ("host", "soccer.committee", "rescue.committee"):
        world.client.force_login(make_caller(role, world.tournament))
        page = world.client.get(world.url, {"type": "change", "status": "dropped"})
        history = world.client.get(lookup, {"email": "h1@example.test"})
        visible = role != "rescue.committee"
        assert (dropped.pk in {row.pk for row in page.context["past"]}) is visible
        assert (dropped.pk in {row.pk for row in history.context["deliveries"]}) is visible
        assert world.client.get(_detail(world, dropped)).status_code == (200 if visible else 404)


def test_a_hosts_dropped_held_visitor_record_stays_private_and_is_purged_on_archive(world):
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = True
    conf.save(update_fields=["public_follow_enabled"])
    email = "visitor@example.test"
    follow_url = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.home.pk,
        },
    )
    assert world.client.post(follow_url, {"email": email}).status_code == 302
    follow = TeamFollow.objects.get(email=email)
    assert world.client.post(reverse("core:notify_confirm", args=[follow.token])).status_code == 200
    hold_a_change(world)

    response = world.client.post(world.act, {"row": f"held-{email}", "do": "dont_send"})

    assert response.status_code == 302
    dropped = OutboundEmail.objects.get(to_email=email, kind="change")
    assert dropped.status == "dropped"
    assert world.client.get(_detail(world, dropped)).status_code == 200
    world.client.force_login(make_caller("soccer.committee", world.tournament))
    page = world.client.get(world.url, {"status": "dropped"})
    assert dropped.pk not in {row.pk for row in page.context["past"]}
    assert world.client.get(_detail(world, dropped)).status_code == 404

    world.match.delete()
    world.home.delete()
    assert not TeamFollow.objects.filter(email=email).exists()
    drop_queued_mail(world.tournament)
    forget_followers(world.tournament)
    dropped.refresh_from_db()
    assert dropped.to_email == ""
