"""core.ical.parse: pure parsing of real-world feed shapes."""

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from core.ical.parse import FeedParseError, clean_text, parse_feed

DATA = Path(__file__).parent / "data" / "ical"
BERLIN = ZoneInfo("Europe/Berlin")
WINDOW = (dt.date(2026, 11, 5), dt.date(2026, 11, 8))


def load(name):
    return (DATA / name).read_bytes()


def parse(raw, tz=BERLIN, window=WINDOW):
    return parse_feed(raw, tz=tz, window=window)


def test_google_feed_reads_only_the_allowed_fields():
    result = parse(load("google.ics"))
    lunch, ceremony = result.events
    assert lunch.summary == "Lunch break (caterer)"
    assert lunch.location == "Hall B, east entrance"
    assert lunch.categories == ("Meal",)
    # 11:00 UTC is 12:00 in Berlin (CET)
    assert lunch.starts_at == dt.datetime(2026, 11, 6, 12, 0, tzinfo=BERLIN)
    assert lunch.ends_at == dt.datetime(2026, 11, 6, 13, 0, tzinfo=BERLIN)
    assert lunch.recurrence_key == "" and not lunch.all_day
    assert ceremony.categories == ()
    flat = repr(result.events)
    assert "door code" not in flat and "someone@example.org" not in flat


def test_outlook_windows_zone_name_and_a_localised_summary():
    (event,) = parse(load("outlook.ics")).events
    assert event.starts_at == dt.datetime(2026, 11, 6, 12, 0, tzinfo=BERLIN)
    assert event.ends_at == dt.datetime(2026, 11, 6, 13, 30, tzinfo=BERLIN)
    assert event.summary == "Staff lunch" and event.location == "Cafeteria"


def test_nextcloud_feed():
    (event,) = parse(load("nextcloud.ics")).events
    assert event.summary == "Referee briefing"
    assert event.starts_at.hour == 9


def test_all_day_and_multi_day_are_local_midnight_to_midnight():
    result = parse(load("allday.ics"), window=(dt.date(2026, 11, 6), dt.date(2026, 11, 10)))
    closed, one_day = result.events
    assert closed.all_day
    assert closed.starts_at == dt.datetime(2026, 11, 6, tzinfo=BERLIN)
    assert closed.ends_at == dt.datetime(2026, 11, 9, tzinfo=BERLIN)  # exclusive
    assert one_day.all_day and one_day.ends_at - one_day.starts_at == dt.timedelta(days=1)


def test_recurrence_exdate_and_override():
    result = parse(load("recurring.ics"))
    daily = [e for e in result.events if e.uid == "rec-1"]
    days = [e.starts_at.day for e in daily]
    assert 6 not in days  # EXDATE
    assert days == [5, 7, 8, 9]  # COUNT=5 from Nov 5 minus Nov 6; Nov 9 is in the padding day
    moved = next(e for e in daily if e.starts_at.day == 7)
    assert moved.summary.endswith("(moved)") and moved.starts_at.hour == 15
    # the override keeps the ORIGINAL start as its key so a later move stays one event
    assert moved.recurrence_key == "20261107T110000Z"
    assert all(e.recurrence_key for e in daily)


def test_open_ended_recurrence_is_bounded_by_the_window():
    result = parse(load("recurring.ics"))
    weekly = [e for e in result.events if e.uid == "rec-2"]
    assert len(weekly) == 1 and weekly[0].starts_at.day == 5


def test_cancelled_events_are_dropped_and_counted():
    result = parse(load("cancelled.ics"), window=(dt.date(2026, 11, 6), dt.date(2026, 11, 6)))
    assert [e.summary for e in result.events] == ["Kept meeting"]
    assert result.cancelled == 1


def test_series_outside_the_window_are_counted():
    result = parse(load("google.ics"), window=(dt.date(2026, 12, 1), dt.date(2026, 12, 3)))
    assert result.events == [] and result.outside_window == 2


def _one_event(body: str) -> bytes:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\nUID:x1\r\n"
        + body
        + "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


def test_floating_time_is_read_in_the_tournament_zone():
    raw = _one_event("DTSTART:20261106T120000\r\nDTEND:20261106T130000\r\nSUMMARY:f\r\n")
    (event,) = parse(raw).events
    assert event.starts_at == dt.datetime(2026, 11, 6, 12, 0, tzinfo=BERLIN)
    kolkata = ZoneInfo("Asia/Kolkata")
    (event,) = parse(raw, tz=kolkata).events
    assert event.starts_at.utcoffset() == dt.timedelta(hours=5, minutes=30)
    assert event.starts_at.hour == 12


def test_utc_time_converted_to_a_half_hour_zone():
    raw = _one_event("DTSTART:20261106T060000Z\r\nDTEND:20261106T070000Z\r\nSUMMARY:u\r\n")
    (event,) = parse(raw, tz=ZoneInfo("Asia/Kolkata")).events
    assert (event.starts_at.hour, event.starts_at.minute) == (11, 30)


def test_dst_change_day_keeps_wall_clock_times():
    # Berlin leaves summer time on 2026-10-25; an event on that day keeps its 12:00 local time
    raw = _one_event(
        "DTSTART;TZID=Europe/Berlin:20261025T120000\r\nDTEND;TZID=Europe/Berlin:20261025T130000\r\n"
        "SUMMARY:d\r\n"
    )
    (event,) = parse(raw, window=(dt.date(2026, 10, 25), dt.date(2026, 10, 25))).events
    assert event.starts_at.hour == 12 and event.starts_at.utcoffset() == dt.timedelta(hours=1)


def test_nonexistent_local_time_does_not_crash():
    raw = _one_event(
        "DTSTART;TZID=Europe/Berlin:20260329T023000\r\nDTEND;TZID=Europe/Berlin:20260329T033000\r\n"
        "SUMMARY:gap\r\n"
    )
    result = parse(raw, window=(dt.date(2026, 3, 29), dt.date(2026, 3, 29)))
    assert len(result.events) + result.invalid == 1


def test_unknown_tzid_falls_back_to_tournament_zone_and_is_counted():
    raw = _one_event(
        "DTSTART;TZID=Mars/Olympus:20261106T120000\r\nDTEND;TZID=Mars/Olympus:20261106T130000\r\n"
        "SUMMARY:m\r\n"
    )
    result = parse(raw)
    assert result.unknown_timezone == 1
    assert result.events[0].starts_at == dt.datetime(2026, 11, 6, 12, 0, tzinfo=BERLIN)


def test_duration_instead_of_dtend():
    raw = _one_event("DTSTART:20261106T100000Z\r\nDURATION:PT90M\r\nSUMMARY:d\r\n")
    (event,) = parse(raw).events
    assert event.ends_at - event.starts_at == dt.timedelta(minutes=90)


def test_zero_length_event_is_invalid_not_a_block():
    raw = _one_event("DTSTART:20261106T100000Z\r\nDTEND:20261106T100000Z\r\nSUMMARY:z\r\n")
    result = parse(raw)
    assert result.events == [] and result.invalid == 1


def test_hostile_text_is_neutralised_and_bounded():
    summary = "<script>alert(1)</script>\\nsecond line \U0001f37d‮" + "x" * 500
    raw = _one_event(
        f"DTSTART:20261106T100000Z\r\nDTEND:20261106T110000Z\r\nSUMMARY:{summary}\r\nLOCATION:{'L' * 900}\r\n"
    )
    (event,) = parse(raw).events
    assert "\n" not in event.summary and "‮" not in event.summary
    assert event.summary.startswith("<script>")  # kept as text; the template escapes it
    assert "\U0001f37d" in event.summary
    assert len(event.summary) <= 200 and len(event.location) <= 200


def test_clean_text():
    assert clean_text("a\x00b\x07 \t c\n d", 50) == "ab c d"
    assert clean_text(None, 5) == ""


@pytest.mark.parametrize("raw", [b"", b"   \n", b"hello world", b"<html><body>login</body></html>"])
def test_non_ical_gives_a_clear_error(raw):
    with pytest.raises(FeedParseError):
        parse(raw)


def test_malformed_ical_gives_a_clear_error():
    with pytest.raises(FeedParseError):
        parse(b"BEGIN:VCALENDAR\r\nthis line has no colon\r\nEND:VCALENDAR\r\n")


@override_settings(ICAL_MAX_EVENTS=3)
def test_expansion_over_the_event_cap_is_an_error():
    raw = _one_event(
        "DTSTART:20261105T100000Z\r\nDTEND:20261105T110000Z\r\nRRULE:FREQ=HOURLY\r\nSUMMARY:h\r\n"
    )
    with pytest.raises(FeedParseError, match="more than"):
        parse(raw)


def test_event_without_uid_is_skipped_not_fatal():
    raw = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        b"DTSTART:20261106T100000Z\r\nDTEND:20261106T110000Z\r\nSUMMARY:no uid\r\n"
        b"END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    result = parse(raw)
    assert result.events == [] and result.invalid == 1


def test_one_broken_date_does_not_sink_the_feed():
    raw = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        b"BEGIN:VEVENT\r\nUID:bad\r\nDTSTART:20261106T80000\r\nSUMMARY:bad\r\nEND:VEVENT\r\n"
        b"BEGIN:VEVENT\r\nUID:ok\r\nDTSTART:20261106T100000Z\r\nDTEND:20261106T110000Z\r\nSUMMARY:ok\r\nEND:VEVENT\r\n"
        b"END:VCALENDAR\r\n"
    )
    result = parse(raw)
    assert [e.uid for e in result.events] == ["ok"]
