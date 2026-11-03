"""The sync engine (#411): fetch, parse, diff against the staged occurrences, apply.

``sync_feed`` never raises for a feed problem: a failed fetch or parse is recorded on a
``CalendarSyncRun`` and **never deletes anything**. A sync that would remove most of a feed's
events is *held* until a host applies it (the fuse). Matches are never moved by a sync: new
blocked or soft time that clashes with placed matches is listed on the run.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import zoneinfo
from dataclasses import dataclass

from django.db import transaction
from django.utils.timezone import now as timezone_now

from core.archive import TournamentArchived, lock_tournament
from core.ical import apply
from core.ical.fetch import FeedFetchError, fetch_feed, host_label
from core.ical.parse import FeedParseError, ParsedEvent, ParseResult, parse_feed
from core.ical_models import CalendarFeed, CalendarSyncRun, ImportedEvent

#: Runs kept per feed.
KEEP_RUNS = 30
#: The fuse: a sync removing more than half the feed's events AND at least this many is held.
FUSE_MIN_REMOVALS = 10
MAX_CLASHES = 200
FAILURES_NOTICE = 5
#: "Apply anyway" applies exactly the held plan the host saw, but only while it is this fresh.
HELD_PLAN_MAX_AGE = dt.timedelta(minutes=10)

Status = CalendarSyncRun.Status


@dataclass
class Plan:
    new: list
    changed: list  # (ImportedEvent, parsed, kind, hash)
    unchanged: list
    gone: list  # ImportedEvent rows
    outside: int


def _window(tournament):
    return tournament.start_date, tournament.end_date


def plan_sync(feed: CalendarFeed, parsed: ParseResult) -> Plan:
    """Compare what the feed says with the staged occurrences. Read-only."""
    tournament = feed.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    first, last = _window(tournament)
    rules = list(feed.rules.all())
    existing = {(e.uid, e.recurrence_key): e for e in feed.events.all()}
    seen = set()
    plan = Plan([], [], [], [], outside=parsed.outside_window)
    for item in parsed.events:
        if not apply.touches_tournament(
            item.starts_at, item.ends_at, tz=tz, first=first, last=last
        ):
            plan.outside += 1
            continue
        key = (item.uid, item.recurrence_key)
        if key in seen:
            continue
        seen.add(key)
        current = existing.get(key)
        kind = apply.resolve_kind(
            item,
            override=current.kind_override if current else "",
            rules=rules,
            default=feed.default_kind,
        )
        digest = apply.source_hash(item)
        if current is None:
            plan.new.append((item, kind, digest))
        elif current.source_hash != digest or current.kind != kind:
            plan.changed.append((current, item, kind, digest))
        else:
            plan.unchanged.append(current)
    plan.gone = [event for key, event in existing.items() if key not in seen]
    return plan


def fuse_trips(plan: Plan, total_existing: int) -> bool:
    removing = len(plan.gone)
    return removing >= FUSE_MIN_REMOVALS and removing * 2 > total_existing


def preview(feed_like_url: str, *, tournament, default_kind, rules, fetcher=None) -> dict:
    """What a feed would bring in, without saving anything. Raises ``FeedFetchError`` /
    ``FeedParseError`` (messages are safe to show: they never hold the URL)."""
    fetcher = fetcher or fetch_feed
    result = fetcher(feed_like_url)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    parsed = parse_feed(result.body, tz=tz, window=_window(tournament))
    first, last = _window(tournament)
    counts = {"blocked": 0, "soft": 0, "info": 0, "hidden": 0}
    outside = parsed.outside_window
    sample = []
    for item in parsed.events:
        if not apply.touches_tournament(
            item.starts_at, item.ends_at, tz=tz, first=first, last=last
        ):
            outside += 1
            continue
        kind = apply.resolve_kind(item, override="", rules=rules, default=default_kind)
        counts[kind] += 1
        if len(sample) < 8:
            sample.append((item, kind))
    return {
        "total": sum(counts.values()),
        "counts": counts,
        "outside": outside,
        "cancelled": parsed.cancelled,
        "unknown_timezone": parsed.unknown_timezone,
        "sample": sample,
        "host": host_label(feed_like_url),
    }


def serialise_plan(parsed: ParseResult, *, fetched_at, state) -> dict:
    """What a held sync was planned from: the parsed occurrences (title, time, place, category
    only, never the address) and the fetch state to store when it is applied."""
    return {
        "fetched_at": fetched_at.isoformat(),
        "state": state,
        "cancelled": parsed.cancelled,
        "invalid": parsed.invalid,
        "outside_window": parsed.outside_window,
        "unknown_timezone": parsed.unknown_timezone,
        "events": [
            {
                "uid": e.uid,
                "recurrence_key": e.recurrence_key,
                "summary": e.summary,
                "location": e.location,
                "categories": list(e.categories),
                "starts_at": e.starts_at.isoformat(),
                "ends_at": e.ends_at.isoformat(),
                "all_day": e.all_day,
            }
            for e in parsed.events
        ],
    }


def load_plan(data: dict, tz) -> ParseResult:
    return ParseResult(
        events=[
            ParsedEvent(
                uid=e["uid"],
                recurrence_key=e["recurrence_key"],
                summary=e["summary"],
                location=e["location"],
                categories=tuple(e["categories"]),
                starts_at=dt.datetime.fromisoformat(e["starts_at"]).astimezone(tz),
                ends_at=dt.datetime.fromisoformat(e["ends_at"]).astimezone(tz),
                all_day=e["all_day"],
            )
            for e in data["events"]
        ],
        cancelled=data["cancelled"],
        invalid=data["invalid"],
        outside_window=data["outside_window"],
        unknown_timezone=data["unknown_timezone"],
    )


def held_fresh(run: CalendarSyncRun, now) -> bool:
    """Can ``run`` still be applied as planned? Only a held run with a stored plan under
    ten minutes old."""
    if run is None or run.status != Status.HELD or not run.held_plan or not run.held_detail:
        return False
    try:
        fetched = dt.datetime.fromisoformat(run.held_plan["fetched_at"])
    except KeyError, ValueError:
        return False
    return now - fetched < HELD_PLAN_MAX_AGE


def _team_names(match):
    home = match.home_team.name if match.home_team else (match.home_placeholder or "TBD")
    away = match.away_team.name if match.away_team else (match.away_placeholder or "TBD")
    return f"{home} v {away}"


def clash_rows(tournament, block_ids) -> list[dict]:
    from soccer.schedule_problems import BLOCKED_PERIOD, SOFT_BLOCK, detect_for_blocks

    tz = zoneinfo.ZoneInfo(tournament.timezone)
    rows = []
    for problem in detect_for_blocks(tournament, block_ids):
        if problem.kind not in (BLOCKED_PERIOD, SOFT_BLOCK):
            continue
        rows.append(
            {
                "match_code": problem.match.code,
                "teams": _team_names(problem.match),
                "when": problem.match.scheduled_start.astimezone(tz).strftime("%a %d %b %H:%M"),
                "block": problem.detail,
                "block_id": problem.block_id,
                "problem": "soft block (warning)"
                if problem.kind == SOFT_BLOCK
                else "blocked (error)",
            }
        )
    return rows[:MAX_CLASHES]


def _prune(feed):
    keep = list(feed.runs.values_list("pk", flat=True)[:KEEP_RUNS])
    feed.runs.exclude(pk__in=keep).delete()


def _finish(feed, run, *, status, now, error="", state=None):
    run.status = status
    run.error = error[:300]
    run.finished_at = now
    run.save()
    # An earlier held plan is superseded by this attempt: drop its stored calendar.
    feed.runs.filter(status=Status.HELD).exclude(pk=run.pk).update(held_plan={})
    update = {"last_attempt_at": now}
    if status in (Status.OK, Status.UNCHANGED):
        update.update(last_ok_at=now, last_error="", consecutive_failures=0)
    elif status == Status.ERROR:
        update.update(last_error=error[:300], consecutive_failures=feed.consecutive_failures + 1)
    update.update(state or {})
    for name, value in update.items():
        setattr(feed, name, value)
    feed.save(update_fields=list(update))
    _prune(feed)
    return run


def _archived(run, now):
    """An archived tournament is read-only: the attempt is recorded and nothing else changes."""
    run.status, run.error, run.finished_at = Status.HELD, "The tournament is archived.", now
    run.save()
    return run


def sync_feed(
    feed_id,
    *,
    trigger,
    actor=None,
    now=None,
    apply_held=None,
    fetcher=None,
) -> CalendarSyncRun:
    """Run one sync of ``feed_id`` and return its run row.

    ``apply_held``: the pk of the held run a host chose "Apply anyway" on. While that run is under
    ten minutes old its stored plan is applied as it stands, with no fetch, so exactly what the
    host saw happens. An older one is not applied: the calendar is fetched again and, if it
    still trips the fuse, held again with the new plan. A plan that no longer matches the data
    (more or fewer removals than the host saw) is held again too.
    ``fetcher``: a stand-in for ``fetch_feed`` (tests never touch the network).
    """
    fetcher = fetcher or fetch_feed
    now = now or timezone_now()
    feed = CalendarFeed.objects.select_related("tournament").get(pk=feed_id)
    run = CalendarSyncRun(
        feed=feed, started_at=now, trigger=trigger, status=Status.ERROR, actor=actor
    )
    if feed.tournament.is_archived:
        return _archived(run, now)
    forced = apply_held is not None
    if forced:
        held = feed.runs.filter(pk=apply_held).first()
        latest = feed.runs.first()
        if (
            held is not None
            and latest is not None
            and held.pk == latest.pk
            and held_fresh(held, now)
        ):
            return _apply_held(feed, run, held, now=now, actor=actor)
    try:
        result = fetcher(
            feed.url,
            etag="" if forced else feed.etag,
            last_modified="" if forced else feed.last_modified,
        )
    except FeedFetchError as exc:
        run.save()
        return _finish(feed, run, status=Status.ERROR, now=now, error=str(exc))
    except Exception:  # a bug must not look like a deleted calendar; nothing was changed
        run.save()
        return _finish(feed, run, status=Status.ERROR, now=now, error="The fetch failed.")
    if result.status == "unchanged" and not forced:
        run.save()
        return _finish(feed, run, status=Status.UNCHANGED, now=now)
    body_hash = hashlib.sha256(result.body).hexdigest()
    if result.status == "ok" and body_hash == feed.content_hash and not forced:
        run.save()
        return _finish(
            feed,
            run,
            status=Status.UNCHANGED,
            now=now,
            state={"etag": result.etag, "last_modified": result.last_modified},
        )
    tz = zoneinfo.ZoneInfo(feed.tournament.timezone)
    try:
        parsed = parse_feed(result.body, tz=tz, window=_window(feed.tournament))
    except FeedParseError as exc:
        run.save()
        return _finish(feed, run, status=Status.ERROR, now=now, error=str(exc))
    except Exception:  # never a 500, never a deletion
        run.save()
        return _finish(
            feed, run, status=Status.ERROR, now=now, error="The calendar could not be read."
        )
    state = {"etag": result.etag, "last_modified": result.last_modified, "content_hash": body_hash}
    try:
        with transaction.atomic():
            tournament = lock_tournament(feed.tournament_id)
            feed = (
                CalendarFeed.objects.select_for_update()
                .select_related("tournament")
                .get(pk=feed.pk)
            )
            feed.tournament = tournament
            return _apply(feed, run, parsed, state=state, now=now, actor=actor, fetched_at=now)
    except TournamentArchived:
        return _archived(run, now)


def _apply_held(feed, run, held, *, now, actor) -> CalendarSyncRun:
    """Apply the plan stored on ``held``: the parsed calendar the host saw, no new fetch."""
    tz = zoneinfo.ZoneInfo(feed.tournament.timezone)
    plan_data = held.held_plan
    parsed = load_plan(plan_data, tz)
    try:
        with transaction.atomic():
            tournament = lock_tournament(feed.tournament_id)
            feed = (
                CalendarFeed.objects.select_for_update()
                .select_related("tournament")
                .get(pk=feed.pk)
            )
            feed.tournament = tournament
            return _apply(
                feed,
                run,
                parsed,
                state=plan_data["state"],
                now=now,
                actor=actor,
                fetched_at=dt.datetime.fromisoformat(plan_data["fetched_at"]),
                confirmed=dict(held.held_detail),
            )
    except TournamentArchived:
        return _archived(run, now)


def _apply(feed, run, parsed, *, state, now, actor, fetched_at, confirmed=None) -> CalendarSyncRun:
    """``confirmed``: the ``held_detail`` a host saw and chose to apply. The plan is applied only
    if it still says exactly that; anything else is held again."""
    plan = plan_sync(feed, parsed)
    total_existing = feed.events.count()
    counters = apply.Counters()
    counters.outside_dates = plan.outside
    detail = {"remove": len(plan.gone), "total": total_existing}
    if (confirmed is None and fuse_trips(plan, total_existing)) or (
        confirmed is not None and confirmed != detail
    ):
        run.held_detail = detail
        run.held_plan = serialise_plan(parsed, fetched_at=fetched_at, state=state)
        # The state (hash, ETag) is not stored: the next attempt must see the same change.
        previous = feed.runs.first()
        if (
            previous is not None
            and previous.status == Status.HELD
            and previous.held_detail == run.held_detail
        ):
            previous.finished_at = now
            previous.held_plan = run.held_plan
            previous.save(update_fields=["finished_at", "held_plan"])
            run = previous
        else:
            run.save()
        return _finish(
            feed,
            run,
            status=Status.HELD,
            now=now,
            error="This sync would remove most of the calendar's events.",
        )
    league_ids = list(feed.leagues.values_list("pk", flat=True))
    run.save()
    with apply.ical_context(actor):
        for item, kind, digest in plan.new:
            event = ImportedEvent.objects.create(
                feed=feed,
                uid=item.uid,
                recurrence_key=item.recurrence_key,
                summary=item.summary,
                location=item.location,
                starts_at=item.starts_at,
                ends_at=item.ends_at,
                all_day=item.all_day,
                categories="|".join(item.categories)[:300],
                source_hash=digest,
                kind=kind,
                last_seen_at=now,
            )
            if kind == "hidden":
                counters.hidden += 1
            apply.sync_event_blocks(
                event, feed, league_ids=league_ids, counters=counters, upstream_changed=False
            )
            counters.added += 1
        for event, item, kind, digest in plan.changed:
            event.summary, event.location = item.summary, item.location
            event.starts_at, event.ends_at, event.all_day = (
                item.starts_at,
                item.ends_at,
                item.all_day,
            )
            event.categories = "|".join(item.categories)[:300]
            event.source_hash, event.kind, event.last_seen_at = digest, kind, now
            event.save()
            if kind == "hidden":
                counters.hidden += 1
            apply.sync_event_blocks(
                event, feed, league_ids=league_ids, counters=counters, upstream_changed=True
            )
            counters.updated += 1
        for event in plan.gone:
            apply.remove_event(event, counters)
            counters.removed += 1
        counters.unchanged = len(plan.unchanged)
        counters.hidden += sum(1 for e in plan.unchanged if e.kind == "hidden")
        ImportedEvent.objects.filter(pk__in=[e.pk for e in plan.unchanged]).update(last_seen_at=now)
        apply.log_summary(feed, counters, actor=actor, trigger=run.trigger)
    run.added, run.updated, run.removed = counters.added, counters.updated, counters.removed
    run.unchanged, run.hidden = counters.unchanged, counters.hidden
    run.outside_dates, run.flagged = counters.outside_dates, counters.flagged
    run.held_detail = {}
    run.held_plan = {}
    run.clashes = clash_rows(feed.tournament, counters.touched_blocks)
    return _finish(feed, run, status=Status.OK, now=now, state=state)


def due(feed, now) -> bool:
    """Is a scheduled run due? (``interval_minutes`` since the last attempt.)"""
    if not feed.enabled:
        return False
    if feed.last_attempt_at is None:
        return True
    return feed.last_attempt_at + dt.timedelta(minutes=feed.interval_minutes) <= now


def failing(feed) -> bool:
    return feed.consecutive_failures >= FAILURES_NOTICE


def stale(feed, now) -> bool:
    """Last success older than twice the interval (a banner on the feed page)."""
    if feed.last_ok_at is None:
        return feed.last_attempt_at is not None
    return now - feed.last_ok_at > dt.timedelta(minutes=feed.interval_minutes * 2)
