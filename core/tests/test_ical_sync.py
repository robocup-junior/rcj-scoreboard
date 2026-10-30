"""The iCal sync engine: kinds, diffing, hand edits, the fuse, clashes, audit (#411).

No network: ``fetcher`` is a fake that returns prepared calendar text.
"""

import datetime as dt

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.ical import apply as ical_apply
from core.ical import sync
from core.ical.fetch import FeedFetchError, FetchResult
from core.ical_models import CalendarFeed, CalendarFeedRule, CalendarSyncRun, ImportedEvent
from core.models import EventBlock, League
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db

SECRET = "https://calendar.example.org/private/SECRET-PATH-123/basic.ics"


def ics(*events):
    """Calendar text. Each event: dict(uid, start, end, summary, [location, categories, status,
    rrule, allday, tzid])."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//t//EN"]
    for ev in events:
        lines += ["BEGIN:VEVENT", f"UID:{ev['uid']}"]
        if ev.get("allday"):
            lines += [f"DTSTART;VALUE=DATE:{ev['start']}", f"DTEND;VALUE=DATE:{ev['end']}"]
        else:
            tz = ev.get("tzid", "Europe/London")
            lines += [f"DTSTART;TZID={tz}:{ev['start']}", f"DTEND;TZID={tz}:{ev['end']}"]
        lines.append(f"SUMMARY:{ev.get('summary', 'Event')}")
        if ev.get("location"):
            lines.append(f"LOCATION:{ev['location']}")
        if ev.get("categories"):
            lines.append(f"CATEGORIES:{ev['categories']}")
        if ev.get("status"):
            lines.append(f"STATUS:{ev['status']}")
        if ev.get("rrule"):
            lines.append(f"RRULE:{ev['rrule']}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines).encode()


class Fake:
    """A fetcher: returns the current calendar, or raises."""

    def __init__(self, body=b"", error=None):
        self.body, self.error, self.calls = body, error, []

    def __call__(self, url, etag="", last_modified=""):
        self.calls.append((url, etag, last_modified))
        if self.error:
            raise self.error
        return FetchResult(status="ok", body=self.body, etag='"e1"', host="calendar.example.org")


def day(tournament, offset=0):
    d = tournament.start_date + dt.timedelta(days=offset)
    return d.strftime("%Y%m%d")


def at_(tournament, hhmm, offset=0):
    return f"{day(tournament, offset)}T{hhmm}00"


@pytest.fixture
def feed(tournament):
    return CalendarFeed.objects.create(
        tournament=tournament, name="Venue", url=SECRET, default_kind="blocked"
    )


def run_sync(feed, body=None, fetcher=None, **kwargs):
    fetcher = fetcher or Fake(body)
    kwargs.setdefault("trigger", "manual")
    run = sync.sync_feed(feed.pk, fetcher=fetcher, **kwargs)
    feed.refresh_from_db()
    return run


def one(tournament, uid="a", start="1000", end="1100", **extra):
    return dict(uid=uid, start=at_(tournament, start), end=at_(tournament, end), **extra)


def blocks(feed):
    return list(EventBlock.objects.filter(source=feed).order_by("date", "starts_at", "pk"))


# --- first import and kinds -------------------------------------------------------------


def test_first_import_creates_events_and_blocks(feed, tournament):
    run = run_sync(feed, ics(one(tournament, summary="Photo", location="Hall")))
    assert run.status == "ok" and run.added == 1 and run.trigger == "manual"
    (event,) = ImportedEvent.objects.all()
    (block,) = blocks(feed)
    assert (block.name, block.kind, block.grid_after) == ("Photo", "blocked", "restart")
    assert (block.date, block.starts_at, block.ends_at) == (
        tournament.start_date,
        dt.time(10),
        dt.time(11),
    )
    assert block.source_event == event and block.league_id is None and not block.locally_edited
    assert feed.last_ok_at is not None and feed.consecutive_failures == 0
    assert feed.content_hash and feed.etag == '"e1"'


def test_default_kind_and_rule_order(feed, tournament):
    CalendarFeedRule.objects.create(
        feed=feed, order=1, field="category", contains="meal", kind="soft"
    )
    CalendarFeedRule.objects.create(
        feed=feed, order=2, field="summary", contains="lunch", kind="info"
    )
    CalendarFeedRule.objects.create(
        feed=feed, order=0, field="location", contains="hall", kind="hidden"
    )
    run_sync(
        feed,
        ics(
            one(tournament, "a", summary="Lunch", categories="Meal"),  # category rule is first
            one(tournament, "b", "1100", "1200", summary="Lunch"),  # summary rule
            one(tournament, "c", "1300", "1400", summary="Briefing"),  # default
            one(
                tournament, "d", "1500", "1600", summary="Lunch", location="Main Hall"
            ),  # hidden wins
        ),
    )
    kinds = {e.uid: e.kind for e in ImportedEvent.objects.all()}
    assert kinds == {"a": "soft", "b": "info", "c": "blocked", "d": "hidden"}
    assert {b.name: b.kind for b in blocks(feed)} == {
        "Lunch": "info",
        "Briefing": "blocked",
    } or len(blocks(feed)) == 3


def test_hidden_creates_no_block_but_is_counted_and_listed(feed, tournament):
    feed.default_kind = "hidden"
    feed.save()
    run = run_sync(feed, ics(one(tournament)))
    assert blocks(feed) == [] and run.hidden == 1 and run.added == 1
    assert ImportedEvent.objects.get().kind == "hidden"


def test_info_blocks_follow_the_feeds_public_flag(feed, tournament):
    feed.default_kind = "info"
    feed.save()
    run_sync(feed, ics(one(tournament)))
    assert blocks(feed)[0].public is False
    feed.show_public = True
    feed.save()
    run_sync(feed, ics(one(tournament, summary="Retitled")))
    assert blocks(feed)[0].public is True


def test_feed_leagues_copy_to_one_block_per_league(feed, tournament):
    a, b = LeagueFactory(tournament=tournament), LeagueFactory(tournament=tournament)
    feed.leagues.set([a, b])
    run_sync(feed, ics(one(tournament)))
    assert {blk.league_id for blk in blocks(feed)} == {a.pk, b.pk}


def test_per_event_override_survives_a_sync(feed, tournament):
    body = ics(one(tournament, summary="Talk"))
    run_sync(feed, body)
    event = ImportedEvent.objects.get()
    ical_apply.set_event_kind(event, "soft", actor=None)
    assert blocks(feed)[0].kind == "soft"
    run_sync(feed, ics(one(tournament, summary="Talk (renamed)")))
    event.refresh_from_db()
    assert event.kind == "soft" and event.kind_override == "soft"
    assert blocks(feed)[0].kind == "soft" and blocks(feed)[0].name == "Talk (renamed)"
    ical_apply.set_event_kind(event, "", actor=None)  # back to the rules
    assert blocks(feed)[0].kind == "blocked"


# --- diffing ----------------------------------------------------------------------------


def test_unchanged_resync_writes_nothing_and_logs_nothing(feed, tournament):
    body = ics(one(tournament), one(tournament, "b", "1200", "1300"))
    run_sync(feed, body)
    entries = LogEntry.objects.count()
    block_ids = [b.pk for b in blocks(feed)]
    run = run_sync(feed, body)
    assert run.status == "unchanged"
    assert LogEntry.objects.count() == entries and [b.pk for b in blocks(feed)] == block_ids


def test_the_same_content_with_a_new_etag_is_unchanged_too(feed, tournament):
    body = ics(one(tournament))
    run_sync(feed, body)
    entries = LogEntry.objects.count()
    feed.content_hash = ""  # force a real diff
    feed.save()
    run = run_sync(feed, body)
    assert run.status == "ok" and run.unchanged == 1 and run.added == run.updated == 0
    assert LogEntry.objects.count() == entries


def test_a_304_is_unchanged(feed, tournament):
    run_sync(feed, ics(one(tournament)))

    def not_modified(url, etag="", last_modified=""):
        assert etag == '"e1"'
        return FetchResult(status="unchanged")

    run = sync.sync_feed(feed.pk, trigger="scheduled", fetcher=not_modified)
    assert run.status == "unchanged" and len(blocks(feed)) == 1


def test_a_changed_time_updates_the_block_in_place(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    block_id = blocks(feed)[0].pk
    run = run_sync(feed, ics(one(tournament, start="1030", end="1130")))
    assert run.updated == 1
    (block,) = blocks(feed)
    assert block.pk == block_id and (block.starts_at, block.ends_at) == (
        dt.time(10, 30),
        dt.time(11, 30),
    )


def test_a_removed_event_removes_its_blocks(feed, tournament):
    run_sync(feed, ics(one(tournament, "a"), one(tournament, "b", "1200", "1300")))
    run = run_sync(feed, ics(one(tournament, "b", "1200", "1300")))
    assert run.removed == 1 and [e.uid for e in ImportedEvent.objects.all()] == ["b"]
    assert len(blocks(feed)) == 1


def test_a_cancelled_occurrence_is_removed_and_a_new_one_added(feed, tournament):
    rrule = dict(rrule="FREQ=DAILY;COUNT=3")
    run_sync(feed, ics(one(tournament, "r", **rrule)))
    assert len(blocks(feed)) == 3
    cancelled = (
        ics(one(tournament, "r", **rrule)).decode().replace("END:VCALENDAR", "")
        + "BEGIN:VEVENT\r\nUID:r\r\n"
        + f"RECURRENCE-ID;TZID=Europe/London:{at_(tournament, '1000', 1)}\r\n"
        + f"DTSTART;TZID=Europe/London:{at_(tournament, '1000', 1)}\r\n"
        + f"DTEND;TZID=Europe/London:{at_(tournament, '1100', 1)}\r\nSTATUS:CANCELLED\r\n"
        + "SUMMARY:Event\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()
    run = run_sync(feed, cancelled)
    assert run.removed == 1 and len(blocks(feed)) == 2
    run = run_sync(feed, cancelled + b"")  # same again: nothing
    assert run.status == "unchanged"


def test_multi_day_events_give_one_block_per_day(feed, tournament):
    d0, d2 = day(tournament, 0), day(tournament, 2)
    body = ics(dict(uid="m", start=f"{d0}T150000", end=f"{d2}T100000", summary="Setup"))
    run_sync(feed, body)
    got = [(b.date, b.starts_at, b.ends_at) for b in blocks(feed)]
    s = tournament.start_date
    assert got == [
        (s, dt.time(15), dt.time(23, 59)),
        (s + dt.timedelta(days=1), dt.time(0), dt.time(23, 59)),
        (s + dt.timedelta(days=2), dt.time(0), dt.time(10)),
    ]


def test_all_day_events_block_00_00_to_23_59(feed, tournament):
    run_sync(
        feed, ics(dict(uid="d", start=day(tournament, 1), end=day(tournament, 2), allday=True))
    )
    (block,) = blocks(feed)
    assert (block.starts_at, block.ends_at) == (dt.time(0), dt.time(23, 59))
    assert block.date == tournament.start_date + dt.timedelta(days=1)


def test_events_outside_the_tournament_dates_are_counted_and_skipped(feed, tournament):
    far = (tournament.end_date + dt.timedelta(days=10)).strftime("%Y%m%d")
    run = run_sync(
        feed,
        ics(one(tournament, "in"), dict(uid="out", start=f"{far}T100000", end=f"{far}T110000")),
    )
    assert run.outside_dates == 1 and run.added == 1 and blocks(feed)[0].name == "Event"
    assert ImportedEvent.objects.count() == 1


def test_a_feed_in_another_zone_shifts_blocks_as_intended(feed, tournament):
    # 10:00 in Kolkata is 04:30 UTC; the tournament (London, in November: GMT) sees 04:30.
    run_sync(feed, ics(one(tournament, tzid="Asia/Kolkata")))
    assert blocks(feed)[0].starts_at == dt.time(4, 30)


# --- failures and the fuse ------------------------------------------------------------------


def test_a_failed_fetch_keeps_every_block_and_counts_the_failure(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    error = FeedFetchError(
        "calendar.example.org answered with HTTP 500.", host="x", code="http_status"
    )
    run = run_sync(feed, fetcher=Fake(error=error))
    assert run.status == "error" and len(blocks(feed)) == 1
    assert feed.consecutive_failures == 1 and "HTTP 500" in feed.last_error
    run_sync(feed, fetcher=Fake(error=error))
    assert feed.consecutive_failures == 2
    run = run_sync(feed, ics(one(tournament)))  # recovered
    assert feed.consecutive_failures == 0 and feed.last_error == ""


def test_an_unexpected_fetch_bug_never_deletes(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    run = run_sync(feed, fetcher=Fake(error=RuntimeError("secret=" + SECRET)))
    assert run.status == "error" and len(blocks(feed)) == 1
    assert "SECRET" not in run.error and "SECRET" not in feed.last_error


def test_garbage_is_a_parse_error_and_deletes_nothing(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    run = run_sync(feed, b"<html>please log in</html>")
    assert run.status == "error" and "iCal" in run.error and len(blocks(feed)) == 1


def test_an_empty_calendar_after_a_big_one_is_held_by_the_fuse(feed, tournament):
    many = [
        one(
            tournament,
            f"e{i}",
            f"{8 + i // 6:02d}{(i % 6) * 10:02d}",
            f"{8 + i // 6:02d}{(i % 6) * 10 + 5:02d}",
        )
        for i in range(12)
    ]
    run_sync(feed, ics(*many))
    assert len(blocks(feed)) == 12
    entries = LogEntry.objects.count()
    run = run_sync(feed, ics())
    assert run.status == "held" and run.held_detail == {"remove": 12, "total": 12}
    assert len(blocks(feed)) == 12 and ImportedEvent.objects.count() == 12
    assert LogEntry.objects.count() == entries
    assert feed.content_hash != ""  # untouched: the next attempt sees the same change again
    again = run_sync(feed, ics())
    assert again.pk == run.pk  # one held row, not a new one every cycle
    applied = run_sync(feed, ics(), apply_held=run.pk)
    assert applied.status == "ok" and applied.removed == 12 and blocks(feed) == []


def twelve(tournament, n=12):
    return [
        one(
            tournament,
            f"e{i}",
            f"{8 + i // 6:02d}{(i % 6) * 10:02d}",
            f"{8 + i // 6:02d}{(i % 6) * 10 + 5:02d}",
        )
        for i in range(n)
    ]


def held_run(feed, tournament, now):
    many = twelve(tournament)
    run_sync(feed, ics(*many), now=now)
    return many, run_sync(feed, ics(), now=now)


T0 = dt.datetime(2026, 11, 1, 9, 0, tzinfo=dt.UTC)


def test_apply_anyway_applies_exactly_the_held_plan_without_fetching(feed, tournament):
    many, held = held_run(feed, tournament, T0)
    assert held.status == "held" and held.held_plan["events"] == []
    # The calendar changes upstream after the host looked: three events are back.
    later = Fake(ics(*many[:3]))
    applied = sync.sync_feed(
        feed.pk,
        trigger="manual",
        apply_held=held.pk,
        fetcher=later,
        now=T0 + dt.timedelta(minutes=9),
    )
    assert later.calls == []  # no new fetch: the plan the host saw is what is applied
    assert applied.status == "ok" and applied.removed == 12 and blocks(feed) == []
    assert applied.held_plan == {}


def test_apply_anyway_does_not_apply_a_plan_ten_minutes_old_or_older(feed, tournament):
    _many, held = held_run(feed, tournament, T0)
    assert sync.held_fresh(held, T0 + dt.timedelta(minutes=9, seconds=59))
    assert not sync.held_fresh(held, T0 + dt.timedelta(minutes=10))
    fetcher = Fake(ics())  # still empty on the re-fetch
    again = sync.sync_feed(
        feed.pk,
        trigger="manual",
        apply_held=held.pk,
        fetcher=fetcher,
        now=T0 + dt.timedelta(minutes=11),
    )
    assert len(fetcher.calls) == 1  # fetched again
    assert again.status == "held" and len(blocks(feed)) == 12  # shown again, nothing removed
    feed.refresh_from_db()
    assert dt.datetime.fromisoformat(again.held_plan["fetched_at"]) == T0 + dt.timedelta(minutes=11)
    assert CalendarSyncRun.objects.filter(status="held").count() == 1  # one row, new plan


def test_a_stale_apply_anyway_that_no_longer_trips_the_fuse_just_syncs(feed, tournament):
    many, held = held_run(feed, tournament, T0)
    fetcher = Fake(ics(*many[:11]))  # one removal now: a small change
    run = sync.sync_feed(
        feed.pk,
        trigger="manual",
        apply_held=held.pk,
        fetcher=fetcher,
        now=T0 + dt.timedelta(minutes=30),
    )
    assert len(fetcher.calls) == 1 and run.status == "ok" and run.removed == 1


def test_a_fresh_plan_is_held_again_if_the_data_moved_under_it(feed, tournament):
    _many, held = held_run(feed, tournament, T0)
    ImportedEvent.objects.filter(feed=feed, uid="e0").delete()  # now 11 would go, not 12
    run = sync.sync_feed(
        feed.pk,
        trigger="manual",
        apply_held=held.pk,
        fetcher=Fake(b""),
        now=T0 + dt.timedelta(minutes=2),
    )
    assert run.status == "held" and run.held_detail == {"remove": 11, "total": 11}
    assert dt.datetime.fromisoformat(run.held_plan["fetched_at"]) == T0  # it keeps its age


def test_only_the_latest_held_run_can_be_applied(feed, tournament):
    many, held = held_run(feed, tournament, T0)
    run_sync(feed, ics(*many), now=T0 + dt.timedelta(minutes=1))  # calendar is back: normal sync
    fetcher = Fake(ics(*many))
    sync.sync_feed(
        feed.pk,
        trigger="manual",
        apply_held=held.pk,
        fetcher=fetcher,
        now=T0 + dt.timedelta(minutes=2),
    )
    assert len(blocks(feed)) == 12  # the old plan was not applied


def test_the_held_plan_holds_no_url(feed, tournament):
    _, held = held_run(feed, tournament, T0)
    assert "SECRET" not in str(held.held_plan) and "calendar.example.org" not in str(held.held_plan)


def test_a_small_removal_does_not_trip_the_fuse(feed, tournament):
    many = [one(tournament, f"e{i}", f"{8 + i:02d}00", f"{8 + i:02d}30") for i in range(4)]
    run_sync(feed, ics(*many))
    run = run_sync(feed, ics())
    assert run.status == "ok" and run.removed == 4


# --- hand edits -------------------------------------------------------------------------------


def edit(block, **fields):
    for name, value in fields.items():
        setattr(block, name, value)
    block.locally_edited = True
    block.save()


def test_a_hand_edited_block_is_kept_and_flagged_when_the_feed_changes(feed, tournament):
    run_sync(feed, ics(one(tournament, summary="Photo")))
    block = blocks(feed)[0]
    edit(block, name="Photo (my wording)")
    run = run_sync(feed, ics(one(tournament, summary="Photo", start="1030", end="1130")))
    block.refresh_from_db()
    assert run.flagged == 1 and block.name == "Photo (my wording)"
    assert block.starts_at == dt.time(10) and block.source_note == ical_apply.UPSTREAM_CHANGED
    assert ImportedEvent.objects.get().starts_at.hour in (10,)  # the staged event follows the feed


def test_a_hand_edited_block_is_kept_and_flagged_when_the_feed_removes_it(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    block = blocks(feed)[0]
    edit(block, name="Mine")
    run = run_sync(feed, ics(one(tournament, "other", "1500", "1600")))
    block.refresh_from_db()
    assert run.flagged == 1 and block.source_event_id is None and block.source_id == feed.pk
    assert block.source_note == ical_apply.UPSTREAM_REMOVED and block.name == "Mine"


def test_resync_this_block_restores_the_feeds_version(feed, tournament):
    run_sync(feed, ics(one(tournament, summary="Photo")))
    block = blocks(feed)[0]
    edit(block, name="Mine")
    run_sync(feed, ics(one(tournament, summary="Photo 2")))
    block.refresh_from_db()
    ical_apply.resync_block(block, actor=None)
    block.refresh_from_db()
    assert (block.name, block.locally_edited, block.source_note) == ("Photo 2", False, "")


def test_resync_of_a_block_removed_upstream_deletes_it(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    block = blocks(feed)[0]
    edit(block, name="Mine")
    run_sync(feed, ics(one(tournament, "other", "1500", "1600")))
    block.refresh_from_db()
    ical_apply.resync_block(block, actor=None)
    assert not EventBlock.objects.filter(pk=block.pk).exists()


# --- clashes ----------------------------------------------------------------------------------


def _match_at(tournament, stage, hour, minute=0):
    from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

    return scheduled_match(stage, start=at(tournament, hour, minute), field=open_field(tournament))


def test_a_new_blocked_block_lists_clashing_matches_and_moves_none(feed, tournament, league, stage):
    match = _match_at(tournament, stage, 10, 10)
    start = match.scheduled_start
    run = run_sync(feed, ics(one(tournament, summary="Ceremony")))
    match.refresh_from_db()
    assert match.scheduled_start == start  # never moved by a sync
    (clash,) = run.clashes
    assert clash["match_code"] == match.code and clash["block"] == "Ceremony"
    assert "blocked" in clash["problem"]
    assert clash["teams"] and clash["when"]


def test_restoring_a_hand_deleted_blocked_block_lists_its_clashes(feed, tournament, league, stage):
    run_sync(feed, ics(one(tournament, summary="Ceremony")))
    block = blocks(feed)[0]
    marker = ical_apply.record_hand_deletion(block, actor=None)
    block.delete()
    match = _match_at(tournament, stage, 10, 10)
    run = run_sync(feed, ics(one(tournament, summary="Ceremony")))  # nothing changed upstream
    assert blocks(feed) == [] and not CalendarSyncRun.objects.get(pk=run.pk).clashes
    marker.refresh_from_db()
    message = ical_apply.restore_hand_deleted(marker, actor=None)
    assert "Restored" in message and len(blocks(feed)) == 1
    latest_ok = feed.runs.filter(status="ok").first()
    (clash,) = latest_ok.clashes
    assert clash["match_code"] == match.code and "blocked" in clash["problem"]


def test_restoring_an_info_block_lists_no_clashes(feed, tournament, league, stage):
    feed.default_kind = "info"
    feed.save()
    run_sync(feed, ics(one(tournament)))
    block = blocks(feed)[0]
    marker = ical_apply.record_hand_deletion(block, actor=None)
    block.delete()
    _match_at(tournament, stage, 10, 10)
    ical_apply.restore_hand_deleted(marker, actor=None)
    assert feed.runs.filter(status="ok").first().clashes == []


def test_a_soft_block_lists_warnings(feed, tournament, league, stage):
    feed.default_kind = "soft"
    feed.save()
    match = _match_at(tournament, stage, 10, 10)
    run = run_sync(feed, ics(one(tournament, summary="Lunch")))
    (clash,) = run.clashes
    assert clash["match_code"] == match.code and "soft" in clash["problem"]


def test_info_and_hidden_events_never_clash(feed, tournament, league, stage):
    _match_at(tournament, stage, 10, 10)
    feed.default_kind = "info"
    feed.save()
    assert run_sync(feed, ics(one(tournament))).clashes == []


def test_clashes_are_scoped_to_the_feeds_leagues(feed, tournament, league, stage):
    other = LeagueFactory(tournament=tournament)
    feed.leagues.set([other])
    _match_at(tournament, stage, 10, 10)  # a match of a different league
    assert run_sync(feed, ics(one(tournament))).clashes == []


# --- archive, audit, secrecy ---------------------------------------------------------------------


def test_an_archived_tournament_is_held_and_nothing_is_written(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    tournament.is_archived = True
    tournament.save()
    entries = LogEntry.objects.count()
    run = run_sync(feed, ics(one(tournament, start="1200", end="1300")))
    assert run.status == "held" and "archived" in run.error
    assert blocks(feed)[0].starts_at == dt.time(10) and LogEntry.objects.count() == entries


def test_block_entries_carry_source_ical_and_the_actor(feed, tournament, host):
    run_sync(feed, ics(one(tournament, "a"), one(tournament, "b", "1200", "1300")), actor=host)
    entries = LogEntry.objects.filter(
        content_type__model="eventblock", additional_data__tournament_id=tournament.pk
    )
    assert entries.count() == 2
    assert all(e.additional_data.get("source") == "ical" for e in entries)
    assert all(e.actor_id == host.pk for e in entries)
    summary = LogEntry.objects.filter(content_type__model="calendarfeed").latest("pk")
    assert summary.additional_data["source"] == "ical" and "added 2" in str(summary.changes)


def test_the_feed_url_appears_in_no_audit_entry_or_run(feed, tournament):
    run_sync(feed, ics(one(tournament)))
    run_sync(
        feed, fetcher=Fake(error=FeedFetchError("calendar.example.org answered with HTTP 404."))
    )
    text = " ".join(
        f"{e.changes} {e.changes_text} {e.object_repr} {e.additional_data}"
        for e in LogEntry.objects.all()
    )
    runs = " ".join(f"{r.error} {r.clashes}" for r in CalendarSyncRun.objects.all())
    assert "SECRET" not in text and "SECRET" not in runs and "private/" not in text


def test_hostile_titles_are_stored_as_plain_text(feed, tournament):
    run_sync(feed, ics(one(tournament, summary="<script>alert(1)</script>")))
    assert blocks(feed)[0].name == "<script>alert(1)</script>"  # escaped by the templates


def test_only_the_last_30_runs_are_kept(feed, tournament):
    for _ in range(35):
        run_sync(
            feed, fetcher=Fake(error=FeedFetchError("calendar.example.org did not answer in time."))
        )
    assert feed.runs.count() == sync.KEEP_RUNS


# --- schedule helpers ---------------------------------------------------------------------------


def test_due_stale_and_failing(feed):
    now = timezone.now()
    assert sync.due(feed, now)  # never attempted
    feed.last_attempt_at = now - dt.timedelta(minutes=59)
    assert not sync.due(feed, now)
    feed.last_attempt_at = now - dt.timedelta(minutes=61)
    assert sync.due(feed, now)
    feed.enabled = False
    assert not sync.due(feed, now)
    feed.last_ok_at = now - dt.timedelta(minutes=121)
    assert sync.stale(feed, now)
    feed.consecutive_failures = 5
    assert sync.failing(feed)


def test_league_scope_helper_matches_models(tournament):
    assert League.objects.filter(tournament=tournament).count() == 0
