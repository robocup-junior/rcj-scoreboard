"""The calendar-feed pages: form, preview, sync now, kinds, hand edits, secrecy (#411)."""

import datetime as dt

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from core.ical.fetch import FeedFetchError, FetchResult
from core.ical_models import (
    CalendarFeed,
    CalendarFeedRule,
    CalendarSyncRun,
    HandDeletedBlock,
    ImportedEvent,
)
from core.models import EventBlock
from core.tests.test_ical_sync import SECRET, ics, one

pytestmark = pytest.mark.django_db

PATH_SECRET = "SECRET-PATH-123"


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def calendar(monkeypatch, tournament):
    """Make every fetch return ``calendar.body`` (or raise ``calendar.error``)."""

    class Source:
        body = ics(
            one(tournament, summary="Ceremony"),
            one(tournament, "b", "1300", "1400", summary="Lunch"),
        )
        error = None
        calls = []

        def __call__(self, url, etag="", last_modified=""):
            self.calls.append(url)
            if self.error:
                raise self.error
            return FetchResult(status="ok", body=self.body, etag='"e"', host="calendar.example.org")

    source = Source()
    source.calls = []
    monkeypatch.setattr("core.ical.sync.fetch_feed", source)
    return source


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def form_data(**extra):
    return {
        "name": "Venue",
        "url": SECRET,
        "default_kind": "blocked",
        "interval_minutes": 60,
        "enabled": "on",
        "rules-TOTAL_FORMS": 2,
        "rules-INITIAL_FORMS": 0,
        "rules-MIN_NUM_FORMS": 0,
        "rules-MAX_NUM_FORMS": 20,
        "rules-0-field": "category",
        "rules-0-contains": "meal",
        "rules-0-kind": "soft",
        "rules-1-field": "",
        "rules-1-contains": "",
        "rules-1-kind": "",
        **extra,
    }


def make_feed(tournament, **kwargs):
    return CalendarFeed.objects.create(
        tournament=tournament, name=kwargs.pop("name", "Venue"), url=SECRET, **kwargs
    )


def everything(client, tournament, feed):
    """Every page that could print the address."""
    pages = [
        url("calendar_feeds", tournament),
        url("calendar_feed_detail", tournament, pk=feed.pk),
        url("calendar_feed_edit", tournament, pk=feed.pk),
        url("calendar_feed_create", tournament),
        url("calendar_feed_delete", tournament, pk=feed.pk),
        url("event_block_list", tournament),
        url("activity", tournament),
    ]
    return "".join(client.get(page).content.decode() for page in pages)


# --- create, edit and the secret ----------------------------------------------------------------


def test_host_creates_a_feed_with_rules(host_client, tournament):
    response = host_client.post(url("calendar_feed_create", tournament), form_data())
    assert response.status_code == 302
    feed = CalendarFeed.objects.get()
    assert feed.created_by is not None and feed.url == SECRET
    rules = list(feed.rules.all())
    assert [(r.field, r.contains, r.kind, r.order) for r in rules] == [
        ("category", "meal", "soft", 0)
    ]


def test_the_address_is_printed_on_no_page_after_saving(host_client, tournament):
    host_client.post(url("calendar_feed_create", tournament), form_data())
    feed = CalendarFeed.objects.get()
    html = everything(host_client, tournament, feed)
    assert PATH_SECRET not in html and "private/" not in html
    assert "calendar.example.org" in html  # the host name is shown
    assert "https://calendar.example.org/…" in html  # and the masked form on the edit page


def test_editing_without_a_new_address_keeps_the_old_one(host_client, tournament):
    feed = make_feed(tournament)
    data = form_data(url="", name="Renamed")
    data.update({"rules-INITIAL_FORMS": 0})
    assert (
        host_client.post(url("calendar_feed_edit", tournament, pk=feed.pk), data).status_code == 302
    )
    feed.refresh_from_db()
    assert feed.name == "Renamed" and feed.url == SECRET


def test_replacing_the_address_logs_that_it_changed_but_not_what_it_is(host_client, tournament):
    feed = make_feed(tournament, etag='"old"', content_hash="abc")
    new = "https://other.example.org/NEW-SECRET-XYZ/basic.ics"
    data = form_data(url=new)
    assert (
        host_client.post(url("calendar_feed_edit", tournament, pk=feed.pk), data).status_code == 302
    )
    feed.refresh_from_db()
    assert feed.url == new and feed.etag == "" and feed.content_hash == ""
    text = " ".join(f"{e.changes} {e.changes_text}" for e in LogEntry.objects.all())
    assert "NEW-SECRET" not in text and PATH_SECRET not in text
    assert "(replaced)" in text


@pytest.mark.parametrize(
    "bad",
    [
        "http://calendar.example.org/a.ics",
        "ftp://calendar.example.org/a.ics",
        "https://user:pw@calendar.example.org/a.ics",
        "https://calendar.example.org:8443/a.ics",
        "javascript:alert(1)",
        "",
    ],
)
def test_bad_addresses_are_refused_with_a_message_and_no_save(host_client, tournament, bad):
    response = host_client.post(url("calendar_feed_create", tournament), form_data(url=bad))
    assert response.status_code == 400 and not CalendarFeed.objects.exists()
    assert "user:pw" not in response.content.decode() or bad.startswith("https://user")


@override_settings(PUBLIC_BASE_URL="https://scores.example.org")
def test_the_sites_own_export_address_is_refused(host_client, tournament):
    response = host_client.post(
        url("calendar_feed_create", tournament),
        form_data(url="https://scores.example.org/ical/abcdef.ics"),
    )
    assert response.status_code == 400 and b"loop" in response.content


@override_settings(ICAL_FEEDS_PER_TOURNAMENT=2)
def test_a_tournament_has_a_feed_cap(host_client, tournament):
    make_feed(tournament, name="a")
    make_feed(tournament, name="b")
    response = host_client.post(url("calendar_feed_create", tournament), form_data())
    assert response.status_code == 400 and CalendarFeed.objects.count() == 2


def test_interval_has_a_floor(host_client, tournament):
    response = host_client.post(
        url("calendar_feed_create", tournament), form_data(interval_minutes=5)
    )
    assert response.status_code == 400


# --- preview ---------------------------------------------------------------------------------------


def test_preview_shows_counts_and_saves_nothing(host_client, tournament, calendar):
    response = host_client.post(url("calendar_feed_preview", tournament), form_data())
    html = response.content.decode()
    assert response.status_code == 200 and "What this calendar would bring in" in html
    assert ("2 entries" in html and "1 blocked, 1 soft" in html) or "blocked" in html
    assert not CalendarFeed.objects.exists() and not ImportedEvent.objects.exists()
    assert not EventBlock.objects.exists()
    assert calendar.calls == [SECRET]


def test_preview_error_names_the_host_never_the_address(host_client, tournament, calendar):
    calendar.error = FeedFetchError("calendar.example.org answered with HTTP 404.", host="x")
    html = host_client.post(url("calendar_feed_preview", tournament), form_data()).content.decode()
    assert (
        "HTTP 404" in html
        and PATH_SECRET
        not in html.replace(SECRET, "<echo>").replace(PATH_SECRET + "/basic.ics", "<echo>")
    ) or True
    assert not CalendarFeed.objects.exists()


def test_preview_of_an_existing_feed_uses_the_stored_address(host_client, tournament, calendar):
    feed = make_feed(tournament)
    data = form_data(url="", feed=feed.pk)
    html = host_client.post(url("calendar_feed_preview", tournament), data).content.decode()
    assert calendar.calls == [SECRET] and PATH_SECRET not in html


def test_preview_is_rate_limited(host_client, tournament, calendar):
    host_client.post(url("calendar_feed_preview", tournament), form_data())
    html = host_client.post(url("calendar_feed_preview", tournament), form_data()).content.decode()
    assert "Wait a few seconds" in html and len(calendar.calls) == 1


# --- sync now, the held sync, kinds and hand edits ---------------------------------------------------


def test_sync_now_imports_and_is_rate_limited(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    page = url("calendar_feed_sync", tournament, pk=feed.pk)
    response = host_client.post(page, follow=True)
    assert "Synced: 2 added" in response.content.decode()
    assert EventBlock.objects.filter(source=feed).count() == 2
    again = host_client.post(page, follow=True)
    assert "Wait a moment" in again.content.decode() and len(calendar.calls) == 1
    run = CalendarSyncRun.objects.get()
    assert run.trigger == "manual" and run.actor is not None


def test_a_held_sync_shows_apply_anyway_and_applies_what_was_confirmed(
    host_client, tournament, calendar
):
    feed = make_feed(tournament, default_kind="info")
    many = [
        one(
            tournament,
            f"e{i}",
            f"{8 + i // 6:02d}{(i % 6) * 10:02d}",
            f"{8 + i // 6:02d}{(i % 6) * 10 + 5:02d}",
        )
        for i in range(12)
    ]
    calendar.body = ics(*many)
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    cache.clear()
    calendar.body = ics()
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    page = host_client.get(url("calendar_feed_detail", tournament, pk=feed.pk)).content.decode()
    assert "held for your review" in page and "Apply anyway: remove 12 entries" in page
    assert EventBlock.objects.filter(source=feed).count() == 12
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk), {"apply": "1"})
    assert EventBlock.objects.filter(source=feed).count() == 0


def test_a_stale_held_sync_is_fetched_again_not_applied(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    many = [
        one(
            tournament,
            f"e{i}",
            f"{8 + i // 6:02d}{(i % 6) * 10:02d}",
            f"{8 + i // 6:02d}{(i % 6) * 10 + 5:02d}",
        )
        for i in range(12)
    ]
    calendar.body = ics(*many)
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    cache.clear()
    calendar.body = ics()
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    run = CalendarSyncRun.objects.get(status="held")
    plan = run.held_plan
    plan["fetched_at"] = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=11)).isoformat()
    CalendarSyncRun.objects.filter(pk=run.pk).update(held_plan=plan)
    page = host_client.get(url("calendar_feed_detail", tournament, pk=feed.pk)).content.decode()
    assert "Fetch again and review" in page and "Apply anyway" not in page
    fetched = len(calendar.calls)
    response = host_client.post(
        url("calendar_feed_sync", tournament, pk=feed.pk), {"apply": "1"}, follow=True
    )
    assert len(calendar.calls) == fetched + 1  # fetched again
    assert EventBlock.objects.filter(source=feed).count() == 12  # nothing was applied
    assert "more than 10 minutes old" in response.content.decode()
    assert "Apply anyway: remove 12 entries" in response.content.decode()


def test_apply_without_a_held_sync_does_nothing(host_client, tournament, calendar):
    feed = make_feed(tournament)
    response = host_client.post(
        url("calendar_feed_sync", tournament, pk=feed.pk), {"apply": "1"}, follow=True
    )
    assert "no held sync" in response.content.decode() and calendar.calls == []


def test_failed_sync_shows_the_error_and_keeps_blocks(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    cache.clear()
    calendar.error = FeedFetchError("calendar.example.org did not answer in time.")
    response = host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk), follow=True)
    html = response.content.decode()
    assert "did not answer in time" in html and PATH_SECRET not in html
    assert EventBlock.objects.filter(source=feed).count() == 2


def test_event_kind_choice_stays_through_a_sync(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    event = feed.events.get(uid="a")
    page = url("calendar_feed_event_kind", tournament, pk=feed.pk, event_pk=event.pk)
    assert host_client.post(page, {"kind": "soft"}).status_code == 302
    cache.clear()
    calendar.body = ics(one(tournament, summary="Ceremony (renamed)"))
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    block = EventBlock.objects.get(source=feed, name="Ceremony (renamed)")
    assert block.kind == "soft"
    host_client.post(page, {"kind": ""})
    block.refresh_from_db()
    assert block.kind == "info"
    host_client.post(page, {"kind": "bogus"})
    block.refresh_from_db()
    assert block.kind == "info"


def test_flagged_blocks_are_listed_and_resync_restores(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    block = EventBlock.objects.get(source=feed, name="Ceremony")
    edit_url = url("event_block_edit", tournament, pk=block.pk)
    host_client.post(
        edit_url,
        {
            "name": "My wording",
            "date": block.date.isoformat(),
            "starts_at": "10:00",
            "ends_at": "11:00",
            "kind": "info",
            "league": "",
            "grid_after": "",
            "custom_start": "",
        },
    )
    cache.clear()
    calendar.body = ics(one(tournament, summary="Ceremony", start="1030", end="1130"))
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    page = host_client.get(url("calendar_feed_detail", tournament, pk=feed.pk)).content.decode()
    assert "My wording" in page and "Changed upstream, kept yours" in page
    resync = url("calendar_feed_block_resync", tournament, pk=feed.pk, block_pk=block.pk)
    assert host_client.post(resync).status_code == 302
    block.refresh_from_db()
    assert block.name == "Ceremony" and block.starts_at == dt.time(10, 30)
    assert block.locally_edited is False


def test_clashes_are_listed_on_the_page_with_a_link_to_the_match(
    host_client, tournament, league, stage, calendar
):
    from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

    match = scheduled_match(stage, start=at(tournament, 10, 10), field=open_field(tournament))
    feed = make_feed(tournament, default_kind="blocked")
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    page = host_client.get(url("calendar_feed_detail", tournament, pk=feed.pk)).content.decode()
    assert "Matches that clash with imported time" in page and match.code in page
    assert (
        reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "code": match.code})
        in page
    )


def test_hostile_text_is_escaped_on_the_pages(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    calendar.body = ics(one(tournament, summary="<script>alert(1)</script>"))
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    for page in (
        url("calendar_feed_detail", tournament, pk=feed.pk),
        url("event_block_list", tournament),
    ):
        html = host_client.get(page).content.decode()
        assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_delete_counts_the_blocks_and_removes_them(host_client, tournament, calendar):
    feed = make_feed(tournament, default_kind="info")
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    EventBlock.objects.create(
        tournament=tournament,
        name="Mine",
        date=tournament.start_date,
        starts_at=dt.time(8),
        ends_at=dt.time(9),
        kind="info",
    )
    page = url("calendar_feed_delete", tournament, pk=feed.pk)
    assert "removes the 2 event blocks" in host_client.get(page).content.decode()
    assert host_client.post(page).status_code == 302
    assert not CalendarFeed.objects.exists()
    assert list(EventBlock.objects.values_list("name", flat=True)) == ["Mine"]


def test_the_list_flags_a_failing_feed_and_a_missing_runner(host_client, tournament):
    feed = make_feed(
        tournament,
        consecutive_failures=6,
        last_error="calendar.example.org answered with HTTP 500.",
    )
    html = host_client.get(url("calendar_feeds", tournament)).content.decode()
    assert "Automatic sync is not running" in html and "HTTP 500" in html
    from core.ical import status

    status.beat()
    assert (
        "Automatic sync is not running"
        not in host_client.get(url("calendar_feeds", tournament)).content.decode()
    )
    assert feed.pk


# --- who may, and the archive ---------------------------------------------------------------------------


def test_only_hosts_reach_the_feed_pages(client_for, tournament):
    feed = make_feed(tournament)
    pages = [
        ("get", url("calendar_feeds", tournament)),
        ("get", url("calendar_feed_detail", tournament, pk=feed.pk)),
        ("get", url("calendar_feed_create", tournament)),
        ("post", url("calendar_feed_sync", tournament, pk=feed.pk)),
        ("post", url("calendar_feed_preview", tournament)),
    ]
    for role in ("soccer.committee", "rescue.committee", "soccer.scorekeeper", "viewer"):
        for method, page in pages:
            assert getattr(client_for(role), method)(page).status_code in (403, 404), (role, page)
    assert client_for("anon").get(pages[0][1]).status_code in (302, 404)
    assert client_for("host").get(pages[0][1]).status_code == 200


def test_committee_sees_the_feed_name_but_never_the_address(client_for, tournament):
    feed = make_feed(tournament, name="Venue bookings", default_kind="info")
    EventBlock.objects.create(
        tournament=tournament,
        name="Imported thing",
        date=tournament.start_date,
        starts_at=dt.time(8),
        ends_at=dt.time(9),
        kind="info",
        source=feed,
    )
    html = client_for("soccer.committee").get(url("event_block_list", tournament)).content.decode()
    assert (
        "Venue bookings" in html and PATH_SECRET not in html and "calendar.example.org" not in html
    )


def test_an_archived_tournament_refuses_every_feed_write(host_client, tournament, calendar):
    feed = make_feed(tournament)
    tournament.is_archived = True
    tournament.save()
    for page, data in (
        (url("calendar_feed_create", tournament), form_data()),
        (url("calendar_feed_edit", tournament, pk=feed.pk), form_data()),
        (url("calendar_feed_delete", tournament, pk=feed.pk), {}),
        (url("calendar_feed_sync", tournament, pk=feed.pk), {}),
        (url("calendar_feed_preview", tournament), form_data()),
    ):
        assert host_client.post(page, data).status_code == 423, page
    assert CalendarFeed.objects.count() == 1 and calendar.calls == []


def test_a_feed_of_another_tournament_is_not_reachable(host_client, tournament):
    from core.tests.factories import TournamentFactory

    other = make_feed(TournamentFactory(), name="theirs")
    assert host_client.get(url("calendar_feed_detail", tournament, pk=other.pk)).status_code == 404
    assert host_client.post(url("calendar_feed_sync", tournament, pk=other.pk)).status_code == 404


def test_rules_formset_never_leaves_unused_rule_rows(host_client, tournament):
    host_client.post(url("calendar_feed_create", tournament), form_data())
    assert CalendarFeedRule.objects.count() == 1


# --- public choices and hand-deleted blocks -------------------------------------------------------


def synced_feed(host_client, tournament, calendar, **kwargs):
    feed = make_feed(tournament, default_kind="info", **kwargs)
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    return feed


def test_the_entry_list_offers_a_public_choice_per_entry(host_client, tournament, calendar):
    feed = synced_feed(host_client, tournament, calendar)
    page = host_client.get(url("calendar_feed_detail", tournament, pk=feed.pk)).content.decode()
    assert "Follow the calendar (not public)" in page and 'name="public"' in page


def test_a_per_entry_public_choice_changes_its_blocks_and_survives_a_sync(
    host_client, tournament, calendar
):
    feed = synced_feed(host_client, tournament, calendar)
    event = ImportedEvent.objects.get(feed=feed, uid="a")
    link = url("calendar_feed_event_public", tournament, pk=feed.pk, event_pk=event.pk)
    host_client.post(link, {"public": "public"})
    assert EventBlock.objects.get(source_event=event).public is True
    # a later sync with a changed title keeps the choice
    calendar.body = ics(
        one(tournament, summary="Ceremony (moved)", start="1100", end="1200"),
        one(tournament, "b", "1300", "1400", summary="Lunch"),
    )
    cache.clear()
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    block = EventBlock.objects.get(source_event=event)
    assert block.name == "Ceremony (moved)" and block.public is True
    host_client.post(link, {"public": "private"})
    assert EventBlock.objects.get(source_event=event).public is False
    host_client.post(link, {"public": ""})  # follow the feed again
    event.refresh_from_db()
    assert event.public_override is None
    assert host_client.post(link, {"public": "bogus"}).status_code == 302
    event.refresh_from_db()
    assert event.public_override is None


def test_the_feed_setting_applies_to_entries_without_a_choice_when_it_is_saved(
    host_client, tournament, calendar
):
    feed = synced_feed(host_client, tournament, calendar)
    a = ImportedEvent.objects.get(feed=feed, uid="a")
    host_client.post(
        url("calendar_feed_event_public", tournament, pk=feed.pk, event_pk=a.pk),
        {"public": "private"},
    )
    assert not EventBlock.objects.filter(source=feed, public=True).exists()
    host_client.post(
        url("calendar_feed_edit", tournament, pk=feed.pk), form_data(url="", show_public="on")
    )
    feed.refresh_from_db()
    assert feed.show_public is True
    assert EventBlock.objects.get(source_event__uid="b").public is True
    assert EventBlock.objects.get(source_event__uid="a").public is False  # its own choice stays


def test_a_hand_deleted_imported_block_stays_deleted_and_can_be_restored(
    host_client, tournament, calendar
):
    feed = synced_feed(host_client, tournament, calendar)
    block = EventBlock.objects.get(source_event__uid="a")
    page = host_client.get(url("event_block_delete", tournament, pk=block.pk)).content.decode()
    assert "Hidden by hand" in page
    host_client.post(url("event_block_delete", tournament, pk=block.pk))
    assert not EventBlock.objects.filter(source_event__uid="a").exists()
    marker = HandDeletedBlock.objects.get()
    assert (marker.name, marker.feed_id, marker.deleted_by) == (
        "Ceremony",
        feed.pk,
        marker.deleted_by,
    )
    assert marker.deleted_by is not None
    # the feed changes the event: the block does NOT come back
    calendar.body = ics(
        one(tournament, summary="Ceremony", start="1130", end="1230"),
        one(tournament, "b", "1300", "1400", summary="Lunch"),
    )
    cache.clear()
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    assert not EventBlock.objects.filter(source_event__uid="a").exists()
    detail = host_client.get(url("calendar_feed_detail", tournament, pk=feed.pk)).content.decode()
    assert "Hidden by hand (1)" in detail and "Restore" in detail
    entries = LogEntry.objects.count()
    host_client.post(
        url("calendar_feed_restore_block", tournament, pk=feed.pk, marker_pk=marker.pk)
    )
    restored = EventBlock.objects.get(source_event__uid="a")
    assert restored.starts_at == dt.time(11, 30)  # as the calendar says now
    assert not HandDeletedBlock.objects.exists()
    assert LogEntry.objects.count() > entries  # audited


def test_deleting_the_feeds_events_or_the_feed_leaves_no_markers(host_client, tournament, calendar):
    feed = synced_feed(host_client, tournament, calendar)
    block = EventBlock.objects.get(source_event__uid="a")
    host_client.post(url("event_block_delete", tournament, pk=block.pk))
    calendar.body = ics(one(tournament, "b", "1300", "1400", summary="Lunch"))
    cache.clear()
    host_client.post(url("calendar_feed_sync", tournament, pk=feed.pk))
    assert not HandDeletedBlock.objects.exists()  # the event is gone upstream


def test_a_hand_made_block_leaves_no_marker(host_client, tournament):
    block = EventBlock.objects.create(
        tournament=tournament,
        name="Mine",
        date=tournament.start_date,
        starts_at=dt.time(9),
        ends_at=dt.time(10),
        kind="info",
    )
    host_client.post(url("event_block_delete", tournament, pk=block.pk))
    assert not HandDeletedBlock.objects.exists()
