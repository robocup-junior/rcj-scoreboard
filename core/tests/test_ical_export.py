"""iCal export: feed content, the token route, rate limits, caching, the links page (#411)."""

import datetime as dt
import time
import types
from zoneinfo import ZoneInfo

import django_ratelimit.core
import icalendar
import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.ical import links
from core.ical.export import ExportItem, build_calendar, etag_for
from core.ical.models import CalendarExportLink
from core.models import Stage
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    make_event_block,
)
from soccer.models import Match, ScheduleTemplate
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

LONDON = ZoneInfo("Europe/London")


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(tournament):
    ScheduleTemplate.objects.get_or_create(
        tournament=tournament, defaults={"default_match_duration": dt.timedelta(minutes=20)}
    )
    league = LeagueFactory(tournament=tournament, abbrev="SIR", name="Soccer Infrared")
    other = LeagueFactory(tournament=tournament, abbrev="SOP", name="Soccer Open")
    day = tournament.start_date
    start = dt.datetime.combine(day, dt.time(10, 0), tzinfo=LONDON)
    stage = StageFactory(league=league, status=Stage.Status.OPEN)
    other_stage = StageFactory(league=other, status=Stage.Status.OPEN)
    match = MatchFactory(
        stage=stage,
        scheduled_start=start,
        home_team=TeamFactory(league=league, name="Alpha, Bots; Inc"),
        away_team=TeamFactory(league=league, name="Beta Ümlaut"),
    )
    foreign = MatchFactory(stage=other_stage, scheduled_start=start + dt.timedelta(hours=1))
    return {
        "tournament": tournament,
        "league": league,
        "other": other,
        "stage": stage,
        "match": match,
        "foreign": foreign,
        "start": start,
    }


@pytest.fixture
def small_limits(monkeypatch):
    """The token limit (120 an hour) and the address limit (600 an hour) become 3 and 8, in one
    epoch-aligned window, so the limits can be hit with a few requests."""
    from core.ical import views

    # The shipped limits, pinned here: the test scales exactly these two down.
    assert (views.TOKEN_RATE, views.ADDRESS_RATE) == ("120/h", "600/h")
    split = django_ratelimit.core._split_rate
    scaled = {views.TOKEN_RATE: (3, 3600), views.ADDRESS_RATE: (8, 3600)}
    monkeypatch.setattr(django_ratelimit.core, "_split_rate", lambda r: scaled.get(r) or split(r))
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))


def touch(match, **fields):
    """Change a match the way the app does (``save``), so the audit guard sees a logged write."""
    for name, value in fields.items():
        setattr(match, name, value)
    match.save()


def feed_url(link):
    return reverse("core:ical_feed", args=[link.token])


def fetch(link, client=None, **headers):
    return (client or Client()).get(feed_url(link), **headers)


def parse(response):
    return icalendar.Calendar.from_ical(response.content)


def events(response):
    return list(parse(response).walk("VEVENT"))


def match_events(response):
    """The match rows of a feed (the blocks are no matches)."""
    return [e for e in events(response) if "(SIR)" in str(e["SUMMARY"])]


def event_link(tournament):
    return links.get_or_create_link(tournament, "event")[0]


def league_link(tournament, league):
    return links.get_or_create_link(tournament, "league", league=league)[0]


# --- content --------------------------------------------------------------------------------


@pytest.mark.sweep
def test_the_feeds(world):
    """One scenario over the event and league feeds: headers, scope, times, caching, what is
    left out, the cap. ``cache.clear()`` stands for the minute after which a feed is rebuilt."""
    t, league = world["tournament"], world["league"]
    make_event_block(
        tournament=t,
        name="Opening",
        date=t.start_date,
        starts_at=dt.time(9),
        ends_at=dt.time(9, 45),
        kind="blocked",
        grid_after="restart",
    )
    response = fetch(event_link(t))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/calendar; charset=utf-8"
    assert response["Cache-Control"] == "private, max-age=300"
    assert response["Content-Disposition"].startswith("inline")
    cal = parse(response)
    assert cal["X-WR-CALNAME"] == f"{t.name} - Whole tournament"
    assert cal["X-WR-TIMEZONE"] == "Europe/London"
    assert cal["X-PUBLISHED-TTL"] == "PT1H"
    assert b"REFRESH-INTERVAL;VALUE=DURATION:PT1H" in response.content
    summaries = sorted(str(e["SUMMARY"]) for e in cal.walk("VEVENT"))
    assert len(summaries) == 3
    assert "Opening" in summaries
    assert any(s.startswith("Soccer: Alpha, Bots; Inc v Beta Ümlaut (SIR)") for s in summaries)
    first = sorted(str(e["UID"]) for e in cal.walk("VEVENT"))
    cache.clear()
    second = sorted(str(e["UID"]) for e in events(fetch(event_link(t))))
    assert first == second and len(set(first)) == len(first), "uids are unique and stable"
    assert any(uid.startswith("match-") for uid in first)

    response = fetch(league_link(t, league))
    (event,) = match_events(response)
    assert "(SIR)" in str(event["SUMMARY"])
    assert str(parse(response)["X-WR-CALNAME"]).endswith("Soccer Infrared")
    start = event["DTSTART"].dt
    assert start == world["start"].astimezone(dt.UTC) and start.utcoffset() == dt.timedelta(0)
    slot = ScheduleTemplate.objects.get(tournament=t).default_match_duration
    assert event["DTEND"].dt - start == slot
    assert b"DTSTART:" in response.content
    with override_settings(PUBLIC_BASE_URL="https://scores.example.org"):
        cache.clear()
        (event,) = match_events(fetch(league_link(t, league)))
        assert str(event["UID"]).endswith("@scores.example.org")

    # The built body is cached for a minute; a match's own duration then overrides the slot.
    touch(world["match"], duration=dt.timedelta(minutes=35))
    (event,) = match_events(fetch(league_link(t, league)))
    assert event["DTEND"].dt - event["DTSTART"].dt == slot, "still the cached body"
    cache.clear()
    (event,) = match_events(fetch(league_link(t, league)))
    assert event["DTEND"].dt - event["DTSTART"].dt == dt.timedelta(minutes=35)

    # A league feed has the global blocks and its own, not another league's.
    common = {"tournament": t, "date": t.start_date, "kind": "info", "grid_after": ""}
    for name, owner in (("Global", None), ("Mine", league), ("Theirs", world["other"])):
        make_event_block(
            name=name, starts_at=dt.time(8), ends_at=dt.time(9), league=owner, **common
        )
    touch(world["match"], away_team=None, away_placeholder="Winner of QF1")
    stage, start = world["stage"], world["start"]
    MatchFactory(stage=stage, scheduled_start=start, status=Match.Status.CANCELLED)
    MatchFactory(stage=stage, scheduled_start=None)
    MatchFactory(stage=stage, scheduled_start=start, is_bye=True, away_team=None)
    MatchFactory(stage=stage, scheduled_start=start, visibility="internal")
    cache.clear()
    items = events(fetch(league_link(t, league)))
    names = {str(e["SUMMARY"]) for e in items}
    assert {"Global", "Mine"} <= names and "Theirs" not in names
    # Cancelled, internal, unplaced and bye rows are left out; a placeholder reads readably.
    [match] = [str(e["SUMMARY"]) for e in items if "(SIR)" in str(e["SUMMARY"])]
    assert "v Winner QF1 (SIR)" in match

    with override_settings(ICAL_EXPORT_MAX_EVENTS=2):
        cache.clear()
        assert len(events(fetch(league_link(t, league)))) == 2


def test_special_characters_round_trip():
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    body = build_calendar(
        [
            ExportItem(
                key="x-1",
                summary="Semi, final; Über\nline two \U0001f916",
                starts_at=dt.datetime(2026, 11, 6, 10, tzinfo=dt.UTC),
                ends_at=dt.datetime(2026, 11, 6, 11, tzinfo=dt.UTC),
                location="Hall A, Stage; north",
                categories=("SIR", "Match"),
            )
        ],
        name="T - X",
        timezone="Europe/Berlin",
        host="h.example",
        now=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )
    assert all(len(line) <= 75 for line in body.split(b"\r\n"))
    (event,) = icalendar.Calendar.from_ical(body).walk("VEVENT")
    assert str(event["SUMMARY"]) == "Semi, final; Über\nline two \U0001f916"
    assert str(event["LOCATION"]) == "Hall A, Stage; north"


@pytest.mark.sweep
def test_times_correct_for_a_half_hour_zone_and_across_dst():
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    kolkata = dt.datetime(2026, 11, 6, 10, tzinfo=ZoneInfo("Asia/Kolkata"))
    # London goes back from BST to GMT on 2026-10-25: 10:00 local is 09:00Z before, 10:00Z after
    before = dt.datetime(2026, 10, 24, 10, tzinfo=LONDON)
    after = dt.datetime(2026, 10, 26, 10, tzinfo=LONDON)
    items = [
        ExportItem(key=f"k{i}", summary="s", starts_at=s, ends_at=s + dt.timedelta(hours=1))
        for i, s in enumerate((kolkata, before, after))
    ]
    body = build_calendar(
        items, name="n", timezone="UTC", host="h", now=dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    )
    starts = sorted(e["DTSTART"].dt for e in icalendar.Calendar.from_ical(body).walk("VEVENT"))
    assert starts == [
        dt.datetime(2026, 10, 24, 9, tzinfo=dt.UTC),
        dt.datetime(2026, 10, 26, 10, tzinfo=dt.UTC),
        dt.datetime(2026, 11, 6, 4, 30, tzinfo=dt.UTC),
    ]


@pytest.mark.sweep
def test_etag_ignores_the_build_time():
    assert etag_for(b"x\r\nDTSTAMP:1\r\ny") == etag_for(b"x\r\nDTSTAMP:2\r\ny")


# --- the token route ------------------------------------------------------------------------


@pytest.mark.sweep
def test_the_token_route(world):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    t = world["tournament"]
    link = event_link(t)
    first_token = link.token
    assert fetch(link).status_code == 200
    assert Client().post(feed_url(link)).status_code == 405
    tokens = {
        first_token,
        league_link(t, world["league"]).token,
        league_link(t, world["other"]).token,
    }
    assert len(tokens) == 3 and all(len(token) == 43 for token in tokens)
    # Rotating invalidates the old token at once.
    links.rotate_link(link)
    assert Client().get(f"/ical/{first_token}.ics").status_code == 404
    assert fetch(link).status_code == 200
    assert link.rotated_at is not None
    # An unknown, a malformed and a revoked token are the same 404.
    links.revoke_link(link)
    revoked = fetch(link)
    unknown = Client().get(reverse("core:ical_feed", args=["a" * 43]))
    malformed = Client().get(reverse("core:ical_feed", args=["short"]))
    assert {revoked.status_code, unknown.status_code, malformed.status_code} == {404}
    assert revoked.content == unknown.content == malformed.content
    # The token never reaches the audit log, whose entries are create, rotate and revoke.
    entries = list(LogEntry.objects.filter(additional_data__tournament_id=t.pk))
    text = " ".join(f"{e.changes} {e.changes_text} {e.object_repr}" for e in entries)
    assert first_token not in text and link.token not in text
    actions = [
        e
        for e in entries
        if e.object_pk == str(link.pk) and e.content_type.model == "calendarexportlink"
    ]
    assert [bool(e.changes) for e in actions] == [True, True, True]
    assert any("rotated_at" in e.changes for e in actions)
    assert any("revoked_at" in e.changes for e in actions)

    # The ETag gives a 304 and survives a rebuild, but not a change.
    link = league_link(t, world["league"])
    etag = fetch(link)["ETag"]
    assert fetch(link, HTTP_IF_NONE_MATCH=etag).status_code == 304
    cache.clear()  # a rebuild carries a new DTSTAMP, but the same validator
    assert fetch(link)["ETag"] == etag
    touch(world["match"], scheduled_start=world["start"] + dt.timedelta(hours=5))
    cache.clear()
    assert fetch(link, HTTP_IF_NONE_MATCH=etag).status_code == 200

    # last_used is bumped at most hourly and not logged; an archived tournament serves, no write.
    link = league_link(t, world["other"])
    assert link.last_used_at is None
    fetch(link)
    link.refresh_from_db()
    used = link.last_used_at
    assert used is not None
    fetch(link)
    link.refresh_from_db()
    assert link.last_used_at == used
    CalendarExportLink.objects.filter(pk=link.pk).update(
        last_used_at=timezone.now() - dt.timedelta(hours=2)
    )
    fetch(link)
    link.refresh_from_db()
    assert link.last_used_at > timezone.now() - dt.timedelta(minutes=5)
    assert not LogEntry.objects.filter(changes__has_key="last_used_at").exists()
    CalendarExportLink.objects.filter(pk=link.pk).update(last_used_at=None)
    t.is_archived = True
    t.save()
    assert fetch(link).status_code == 200
    link.refresh_from_db()
    assert link.last_used_at is None


@override_settings(PUBLIC_BASE_URL="", RATELIMIT_ENABLE=True)
def test_a_token_and_an_address_are_limited_apart(world, small_limits):
    """The limits are 120 an hour per token and 600 per address (see ``small_limits``)."""
    link = event_link(world["tournament"])
    client = Client()
    assert [client.get(feed_url(link)).status_code for _ in range(3)] == [200] * 3
    response = client.get(feed_url(link))
    assert response.status_code == 429 and int(response["Retry-After"]) > 0
    assert client.get(feed_url(link)).status_code == 429
    other = league_link(world["tournament"], world["league"])
    assert client.get(feed_url(other)).status_code == 200  # per-token buckets are apart
    unknown = [
        client.get(reverse("core:ical_feed", args=[f"{i:043d}"])).status_code for i in range(3)
    ]
    assert unknown == [404, 404, 429], "unknown tokens are limited by address, not by token"


# --- the links page -------------------------------------------------------------------------


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.mark.sweep
def test_host_creates_rotates_and_revokes_event_and_league_links(world, host_client):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    t = world["tournament"]
    page = host_client.get(url("ical_links", t))
    assert page.status_code == 200 and "Whole tournament" in page.content.decode()
    for _ in range(2):  # creating twice gives one link
        assert host_client.post(url("ical_link_create", t), {"scope": "event"}).status_code == 302
    assert (
        host_client.post(
            url("ical_link_create", t), {"scope": "league", "league": world["league"].pk}
        ).status_code
        == 302
    )
    event = CalendarExportLink.objects.get(scope="event")
    assert event.created_by is not None
    html = host_client.get(url("ical_links", t)).content.decode()
    assert event.token in html  # the host sees the URL
    assert "Rotate..." in html and "Revoke..." in html
    assert "Everyone subscribed to the old link stops getting updates" in html
    old = event.token
    host_client.post(url("ical_link_rotate", t, pk=event.pk))
    event.refresh_from_db()
    assert event.token != old
    host_client.post(url("ical_link_revoke", t, pk=event.pk))
    event.refresh_from_db()
    assert event.revoked_at is not None
    # a second create after a revoke makes a fresh active link
    host_client.post(url("ical_link_create", t), {"scope": "event"})
    assert CalendarExportLink.objects.filter(scope="event", revoked_at__isnull=True).count() == 1
    # another tournament's link cannot be rotated
    foreign = links.get_or_create_link(TournamentFactory(), "event")[0]
    assert host_client.post(url("ical_link_rotate", t, pk=foreign.pk)).status_code == 404
    foreign.refresh_from_db()
    assert foreign.rotated_at is None
    # an archived tournament refuses creating, rotating and revoking
    link = league_link(t, world["other"])
    t.is_archived = True
    t.save()
    assert (
        host_client.post(
            url("ical_link_create", t), {"scope": "league", "league": world["other"].pk}
        ).status_code
        == 423
    )
    assert host_client.post(url("ical_link_rotate", t, pk=link.pk)).status_code == 423
    assert host_client.post(url("ical_link_revoke", t, pk=link.pk)).status_code == 423


def test_committee_cannot_create_the_event_link_and_sees_the_link_not_the_controls(
    world, client_for
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    t = world["tournament"]
    link = league_link(t, world["league"])
    committee = client_for("soccer.committee")
    page = committee.get(url("ical_links", t))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Whole tournament" not in html
    assert link.token in html and "Rotate" not in html and "Revoke" not in html
    assert committee.post(url("ical_link_create", t), {"scope": "event"}).status_code == 403
    assert not CalendarExportLink.objects.filter(scope="event").exists()
    assert (
        committee.post(
            url("ical_link_create", t), {"scope": "league", "league": world["league"].pk}
        ).status_code
        == 302
    )


@pytest.mark.sweep
def test_one_active_link_per_target_and_the_scope_target_pairing_are_database_rules(world):
    t = world["tournament"]
    event_link(t)
    for fields in (
        {"scope": "event"},  # a second active link for the target
        {"scope": "league"},  # a league scope needs its league
        {"scope": "event", "league": world["league"]},  # an event scope has none
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            CalendarExportLink.objects.create(tournament=t, **fields)
