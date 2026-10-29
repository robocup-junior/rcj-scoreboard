"""Feed models, imported-block columns and their audit rules (#411)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.ical_models import CalendarFeed, CalendarFeedRule, ImportedEvent
from core.models import EventBlock
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db

SECRET = "https://calendar.example.org/private/SECRET-PATH-123/basic.ics"


def feed(tournament, **kwargs):
    return CalendarFeed.objects.create(
        tournament=tournament,
        name=kwargs.pop("name", "Venue"),
        url=kwargs.pop("url", SECRET),
        **kwargs,
    )


def test_feed_url_is_validated_and_normalised(tournament):
    good = CalendarFeed(tournament=tournament, name="x", url="webcal://calendar.example.org/a.ics")
    good.full_clean()
    assert good.url == "https://calendar.example.org/a.ics"
    for bad in ("http://calendar.example.org/a.ics", "https://user:pw@calendar.example.org/a.ics"):
        with pytest.raises(ValidationError) as err:
            CalendarFeed(tournament=tournament, name="x", url=bad).full_clean()
        assert "url" in err.value.message_dict


def test_masked_url_never_shows_the_path(tournament):
    assert feed(tournament).masked_url == "https://calendar.example.org/…"


def test_the_feed_url_and_sync_state_never_reach_the_audit_log(tournament):
    league = LeagueFactory(tournament=tournament)
    row = feed(tournament)
    row.leagues.add(league)
    row.url = SECRET + "?changed=SECOND-SECRET"
    row.last_error = "boom"
    row.consecutive_failures = 3
    row.etag = '"x"'
    row.save()
    row.name = "Renamed"
    row.save()
    CalendarFeedRule.objects.create(feed=row, field="summary", contains="lunch", kind="soft")
    entries = LogEntry.objects.filter(additional_data__tournament_id=tournament.pk)
    text = " ".join(f"{e.changes} {e.changes_text} {e.object_repr}" for e in entries)
    assert "SECRET" not in text and "boom" not in text
    assert "Renamed" in text  # the audited fields still log
    assert entries.filter(content_type__model="calendarfeedrule").exists()


def test_a_sync_state_change_alone_writes_no_entry(tournament):
    row = feed(tournament)
    before = LogEntry.objects.count()
    row.consecutive_failures = 1
    row.last_attempt_at = datetime.datetime.now(datetime.UTC)
    row.save()
    assert LogEntry.objects.count() == before


@pytest.mark.parametrize("kwargs", [{"default_kind": "bogus"}, {"interval_minutes": 5}])
def test_feed_constraints(tournament, kwargs):
    with pytest.raises(IntegrityError), transaction.atomic():
        feed(tournament, **kwargs)


def test_imported_event_is_unique_per_occurrence(tournament):
    row = feed(tournament)
    common = {
        "feed": row,
        "summary": "a",
        "starts_at": datetime.datetime(2026, 11, 28, 9, tzinfo=datetime.UTC),
        "ends_at": datetime.datetime(2026, 11, 28, 10, tzinfo=datetime.UTC),
        "source_hash": "h",
        "kind": "blocked",
        "last_seen_at": datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC),
    }
    ImportedEvent.objects.create(uid="u1", recurrence_key="", **common)
    ImportedEvent.objects.create(uid="u1", recurrence_key="20261128T090000Z", **common)
    with pytest.raises(IntegrityError), transaction.atomic():
        ImportedEvent.objects.create(uid="u1", recurrence_key="", **common)


def test_deleting_a_feed_removes_its_blocks_and_keeps_hand_made_ones(tournament):
    row = feed(tournament)
    common = {
        "tournament": tournament,
        "date": tournament.start_date,
        "starts_at": datetime.time(9),
        "ends_at": datetime.time(10),
        "kind": "info",
    }
    EventBlock.objects.create(name="imported", source=row, **common)
    mine = EventBlock.objects.create(name="mine", **common)
    row.delete()
    assert list(EventBlock.objects.all()) == [mine]


def test_block_with_an_event_needs_its_feed(tournament):
    row = feed(tournament)
    event = ImportedEvent.objects.create(
        feed=row,
        uid="u",
        summary="s",
        starts_at=datetime.datetime(2026, 11, 28, 9, tzinfo=datetime.UTC),
        ends_at=datetime.datetime(2026, 11, 28, 10, tzinfo=datetime.UTC),
        source_hash="h",
        kind="info",
        last_seen_at=datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC),
    )
    common = {
        "tournament": tournament,
        "name": "b",
        "date": tournament.start_date,
        "starts_at": datetime.time(9),
        "ends_at": datetime.time(10),
        "kind": "info",
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        EventBlock.objects.create(source_event=event, **common)
    block = EventBlock.objects.create(source=row, source_event=event, **common)
    event.delete()  # gone upstream: the block can stay (SET_NULL), still tied to the feed
    block.refresh_from_db()
    assert block.source_id == row.pk and block.source_event_id is None


def test_editing_an_imported_block_marks_it_locally_edited(tournament, host_client):
    from django.urls import reverse

    row = feed(tournament)
    block = EventBlock.objects.create(
        tournament=tournament,
        name="Imported",
        date=tournament.start_date,
        starts_at=datetime.time(9),
        ends_at=datetime.time(10),
        kind="info",
        source=row,
    )
    url = reverse("tournament:event_block_edit", kwargs={"slug": tournament.slug, "pk": block.pk})
    unchanged = {
        "name": "Imported",
        "public": "on",
        "date": tournament.start_date.isoformat(),
        "starts_at": "09:00",
        "ends_at": "10:00",
        "kind": "info",
        "league": "",
        "grid_after": "",
        "custom_start": "",
    }
    assert host_client.post(url, unchanged).status_code == 302
    block.refresh_from_db()
    assert block.locally_edited is False  # saving without a change is not an edit
    assert host_client.post(url, {**unchanged, "name": "Renamed"}).status_code == 302
    block.refresh_from_db()
    assert block.locally_edited is True and block.name == "Renamed"
    page = host_client.get(
        reverse("tournament:event_block_list", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Imported from Venue" in page and "no longer follows the feed" in page


def test_kind_choices_include_soft(host_client, tournament):
    from django.urls import reverse

    html = host_client.get(
        reverse("tournament:event_block_create", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert 'value="soft"' in html
