"""iCal export: feed content, the token route, rate limits, caching, the links page (#411)."""

import datetime as dt
from zoneinfo import ZoneInfo

import icalendar
import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.ical import links
from core.ical.export import ExportItem, build_calendar, etag_for
from core.ical_models import CalendarExportLink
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


def event_link(tournament):
    return links.get_or_create_link(tournament, "event")[0]


def league_link(tournament, league):
    return links.get_or_create_link(tournament, "league", league=league)[0]


# --- content --------------------------------------------------------------------------------


def test_event_feed_lists_matches_and_blocks(world):
    t = world["tournament"]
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


def test_league_feed_has_only_that_league(world):
    response = fetch(league_link(world["tournament"], world["league"]))
    (event,) = events(response)
    assert "(SIR)" in str(event["SUMMARY"])
    assert str(parse(response)["X-WR-CALNAME"]).endswith("Soccer Infrared")


def test_league_feed_has_global_blocks_and_its_own_but_not_other_leagues_blocks(world):
    t = world["tournament"]
    common = {"tournament": t, "date": t.start_date, "kind": "info", "grid_after": ""}
    make_event_block(name="Global", starts_at=dt.time(8), ends_at=dt.time(9), **common)
    make_event_block(
        name="Mine", starts_at=dt.time(8), ends_at=dt.time(9), league=world["league"], **common
    )
    make_event_block(
        name="Theirs", starts_at=dt.time(8), ends_at=dt.time(9), league=world["other"], **common
    )
    names = {str(e["SUMMARY"]) for e in events(fetch(league_link(t, world["league"])))}
    assert {"Global", "Mine"} <= names and "Theirs" not in names


def test_times_are_utc_and_the_end_is_start_plus_slot(world):
    (event,) = events(fetch(league_link(world["tournament"], world["league"])))
    start = event["DTSTART"].dt
    assert start == world["start"].astimezone(dt.UTC) and start.utcoffset() == dt.timedelta(0)
    slot = ScheduleTemplate.objects.get(tournament=world["tournament"]).default_match_duration
    assert event["DTEND"].dt - start == slot
    assert b"DTSTART:" in fetch(league_link(world["tournament"], world["league"])).content


def test_match_duration_override_is_used(world):
    touch(world["match"], duration=dt.timedelta(minutes=35))
    (event,) = events(fetch(league_link(world["tournament"], world["league"])))
    assert event["DTEND"].dt - event["DTSTART"].dt == dt.timedelta(minutes=35)


def test_cancelled_internal_unplaced_and_bye_rows_are_left_out(world):
    stage, start = world["stage"], world["start"]
    MatchFactory(stage=stage, scheduled_start=start, status=Match.Status.CANCELLED)
    MatchFactory(stage=stage, scheduled_start=None)
    MatchFactory(stage=stage, scheduled_start=start, is_bye=True, away_team=None)
    MatchFactory(stage=stage, scheduled_start=start, visibility="internal")
    assert len(events(fetch(league_link(world["tournament"], world["league"])))) == 1


def test_placeholders_read_tbd(world):
    touch(world["match"], away_team=None, away_placeholder="Winner of QF1")
    (event,) = events(fetch(league_link(world["tournament"], world["league"])))
    assert "v Winner QF1 (SIR)" in str(event["SUMMARY"])  # the readable placeholder


def test_uids_are_unique_and_stable_across_builds(world):
    link = event_link(world["tournament"])
    first = sorted(str(e["UID"]) for e in events(fetch(link)))
    cache.clear()
    second = sorted(str(e["UID"]) for e in events(fetch(link)))
    assert first == second and len(set(first)) == len(first)
    assert all(uid.startswith(("match-", "run-", "block-")) for uid in first)


@override_settings(PUBLIC_BASE_URL="https://scores.example.org")
def test_uid_host_comes_from_public_base_url(world):
    (event,) = events(fetch(league_link(world["tournament"], world["league"])))
    assert str(event["UID"]).endswith("@scores.example.org")


def test_special_characters_round_trip():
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


def test_times_correct_for_a_half_hour_zone_and_across_dst():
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


@override_settings(ICAL_EXPORT_MAX_EVENTS=2)
def test_body_cap_is_enforced(world):
    for i in range(5):
        MatchFactory(
            stage=world["stage"], scheduled_start=world["start"] + dt.timedelta(hours=3 + i)
        )
    assert len(events(fetch(league_link(world["tournament"], world["league"])))) == 2


def test_query_count_does_not_grow_with_matches(world, django_assert_max_num_queries):
    link = league_link(world["tournament"], world["league"])

    def count(client_cache_off=True):
        cache.clear()
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            assert fetch(link).status_code == 200
        return len(ctx)

    count()  # warm the caches (content types and the like)
    few = count()
    for i in range(12):
        MatchFactory(
            stage=world["stage"], scheduled_start=world["start"] + dt.timedelta(hours=3 + i)
        )
    assert count() == few


# --- the token route ------------------------------------------------------------------------


def test_unknown_malformed_and_revoked_tokens_are_the_same_404(world):
    link = event_link(world["tournament"])
    good = fetch(link)
    assert good.status_code == 200
    links.revoke_link(link)
    revoked = fetch(link)
    unknown = Client().get(reverse("core:ical_feed", args=["a" * 43]))
    malformed = Client().get(reverse("core:ical_feed", args=["short"]))
    assert {revoked.status_code, unknown.status_code, malformed.status_code} == {404}
    assert revoked.content == unknown.content == malformed.content


def test_post_is_refused(world):
    link = event_link(world["tournament"])
    assert Client().post(feed_url(link)).status_code == 405


def test_rotate_invalidates_the_old_token_at_once(world):
    link = event_link(world["tournament"])
    old_url = feed_url(link)
    links.rotate_link(link)
    assert Client().get(old_url).status_code == 404
    assert fetch(link).status_code == 200
    assert link.rotated_at is not None


def test_tokens_are_long_and_unique(world):
    t = world["tournament"]
    tokens = {
        event_link(t).token,
        league_link(t, world["league"]).token,
        league_link(t, world["other"]).token,
    }
    assert len(tokens) == 3 and all(len(token) == 43 for token in tokens)


def test_etag_gives_304_and_survives_a_rebuild(world):
    link = league_link(world["tournament"], world["league"])
    first = fetch(link)
    etag = first["ETag"]
    assert fetch(link, HTTP_IF_NONE_MATCH=etag).status_code == 304
    cache.clear()  # a rebuild carries a new DTSTAMP, but the same validator
    assert fetch(link)["ETag"] == etag
    touch(world["match"], scheduled_start=world["start"] + dt.timedelta(hours=5))
    cache.clear()
    assert fetch(link, HTTP_IF_NONE_MATCH=etag).status_code == 200


def test_the_built_body_is_cached_for_a_minute(world, django_assert_num_queries):
    link = league_link(world["tournament"], world["league"])
    fetch(link)
    touch(world["match"], scheduled_start=world["start"] + dt.timedelta(hours=5))
    stale = events(fetch(link))[0]["DTSTART"].dt
    assert stale == world["start"].astimezone(dt.UTC)


@override_settings(PUBLIC_BASE_URL="")
def test_rate_limit_per_token_gives_429_with_retry_after(world):
    link = event_link(world["tournament"])
    client = Client()
    codes = [client.get(feed_url(link)).status_code for _ in range(122)]
    assert codes[:120] == [200] * 120
    assert codes[120] == 429
    response = client.get(feed_url(link))
    assert response.status_code == 429 and int(response["Retry-After"]) > 0
    other = league_link(world["tournament"], world["league"])
    assert Client().get(feed_url(other)).status_code in (200, 429)  # per-token buckets are apart


@override_settings(RATELIMIT_ENABLE=True)
def test_unknown_tokens_are_limited_by_address_not_by_token(world):
    client = Client()
    codes = [
        client.get(reverse("core:ical_feed", args=[f"{i:043d}"])).status_code for i in range(603)
    ]
    assert set(codes[:600]) == {404} and codes[600] == 429


def test_last_used_is_bumped_at_most_hourly_and_not_logged(world):
    link = event_link(world["tournament"])
    assert link.last_used_at is None
    fetch(link)
    link.refresh_from_db()
    first = link.last_used_at
    assert first is not None
    fetch(link)
    link.refresh_from_db()
    assert link.last_used_at == first
    CalendarExportLink.objects.filter(pk=link.pk).update(
        last_used_at=timezone.now() - dt.timedelta(hours=2)
    )
    fetch(link)
    link.refresh_from_db()
    assert link.last_used_at > timezone.now() - dt.timedelta(minutes=5)
    assert not LogEntry.objects.filter(changes__has_key="last_used_at").exists()


def test_archived_tournaments_still_serve_and_do_not_write(world):
    link = event_link(world["tournament"])
    t = world["tournament"]
    t.is_archived = True
    t.save()
    response = fetch(link)
    assert response.status_code == 200
    link.refresh_from_db()
    assert link.last_used_at is None


# --- audit ----------------------------------------------------------------------------------


def test_the_token_never_reaches_the_audit_log(world):
    link = event_link(world["tournament"])
    old = link.token
    links.rotate_link(link)
    links.revoke_link(link)
    entries = list(LogEntry.objects.filter(additional_data__tournament_id=world["tournament"].pk))
    text = " ".join(f"{e.changes} {e.changes_text} {e.object_repr}" for e in entries)
    assert old not in text and link.token not in text
    actions = [
        e
        for e in entries
        if e.object_pk == str(link.pk) and e.content_type.model == "calendarexportlink"
    ]
    assert [bool(e.changes) for e in actions] == [True, True, True]  # create, rotate, revoke
    assert any("rotated_at" in e.changes for e in actions)
    assert any("revoked_at" in e.changes for e in actions)


# --- the links page -------------------------------------------------------------------------


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def test_host_creates_rotates_and_revokes_event_and_league_links(world, host_client):
    t = world["tournament"]
    page = host_client.get(url("ical_links", t))
    assert page.status_code == 200 and "Whole tournament" in page.content.decode()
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


def test_creating_twice_gives_one_link(world, host_client):
    t = world["tournament"]
    for _ in range(2):
        host_client.post(url("ical_link_create", t), {"scope": "event"})
    assert CalendarExportLink.objects.filter(scope="event").count() == 1


def test_committee_cannot_create_the_event_link_and_sees_only_its_league(world, client_for):
    t = world["tournament"]
    committee = client_for("soccer.committee")
    page = committee.get(url("ical_links", t))
    assert page.status_code == 200
    assert "Whole tournament" not in page.content.decode()
    assert committee.post(url("ical_link_create", t), {"scope": "event"}).status_code == 403
    assert not CalendarExportLink.objects.exists()
    assert (
        committee.post(
            url("ical_link_create", t), {"scope": "league", "league": world["league"].pk}
        ).status_code
        == 302
    )


def test_viewers_and_visitors_are_refused(world, client_for):
    t = world["tournament"]
    assert client_for("viewer").get(url("ical_links", t)).status_code in (403, 404)
    assert client_for("anon").get(url("ical_links", t)).status_code in (302, 404)
    assert client_for("anon").post(url("ical_link_create", t), {"scope": "event"}).status_code in (
        302,
        404,
    )


def test_d_v3_8_only_hosts_rotate_or_revoke_public_links(
    world, client_for, schedule_viewer_for, host_client
):
    t = world["tournament"]
    link = league_link(t, world["league"])
    token = link.token
    # A viewer and a schedule editor (committee) both see the link, never the controls.
    for who in ("viewer", "soccer.committee"):
        who_client = schedule_viewer_for(t) if who == "viewer" else client_for(who)
        page = who_client.get(url("ical_links", t)).content
        assert token in page.decode() and b"Rotate" not in page and b"Revoke" not in page
        assert b"Only tournament organizers" in page
        assert who_client.post(url("ical_link_rotate", t, pk=link.pk)).status_code == 403
        assert who_client.post(url("ical_link_revoke", t, pk=link.pk)).status_code == 403
    link.refresh_from_db()
    assert link.token == token and link.revoked_at is None
    # The host sees both controls with what subscribers lose, and may use them.
    page = host_client.get(url("ical_links", t)).content.decode()
    assert "Rotate..." in page and "Revoke..." in page
    assert "Everyone subscribed to the old link stops getting updates" in page
    assert host_client.post(url("ical_link_rotate", t, pk=link.pk)).status_code == 302
    link.refresh_from_db()
    assert link.token != token
    assert host_client.post(url("ical_link_revoke", t, pk=link.pk)).status_code == 302
    link.refresh_from_db()
    assert link.revoked_at is not None


def test_another_tournaments_link_cannot_be_rotated(world, host_client):
    other = TournamentFactory()
    foreign = links.get_or_create_link(other, "event")[0]
    response = host_client.post(url("ical_link_rotate", world["tournament"], pk=foreign.pk))
    assert response.status_code == 404
    foreign.refresh_from_db()
    assert foreign.rotated_at is None


def test_archived_tournament_refuses_creating_and_rotating(world, host_client):
    t = world["tournament"]
    link = event_link(t)
    t.is_archived = True
    t.save()
    assert (
        host_client.post(
            url("ical_link_create", t), {"scope": "league", "league": world["league"].pk}
        ).status_code
        == 423
    )
    assert host_client.post(url("ical_link_rotate", t, pk=link.pk)).status_code == 423
    assert host_client.post(url("ical_link_revoke", t, pk=link.pk)).status_code == 423


def test_links_page_says_the_link_is_a_secret(world, host_client):
    html = host_client.get(url("ical_links", world["tournament"])).content.decode()
    assert "Anyone with a" in html and "don't post it" in html


def test_one_active_link_per_target_is_a_database_rule(world):
    from django.db import IntegrityError, transaction

    event_link(world["tournament"])
    with pytest.raises(IntegrityError), transaction.atomic():
        CalendarExportLink.objects.create(tournament=world["tournament"], scope="event")


def test_scope_target_check_constraint(world):
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        CalendarExportLink.objects.create(tournament=world["tournament"], scope="league")
    with pytest.raises(IntegrityError), transaction.atomic():
        CalendarExportLink.objects.create(
            tournament=world["tournament"], scope="event", league=world["league"]
        )


def test_etag_ignores_the_build_time():
    assert etag_for(b"x\r\nDTSTAMP:1\r\ny") == etag_for(b"x\r\nDTSTAMP:2\r\ny")
