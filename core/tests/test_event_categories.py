"""P-C2: event categories: the seed, the first category as the kind, the categories view."""

import re

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.notifications.models import ReminderRule
from core.team_events import categories as cats
from core.team_events.models import EventCategory
from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.django_db


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def make_event(tournament, **fields):
    import datetime

    start = datetime.datetime(2026, 7, 10, 9, tzinfo=datetime.UTC)
    return TeamEvent.objects.create(
        tournament=tournament,
        name=fields.pop("name", "E"),
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=15),
        **fields,
    )


def test_a_new_tournament_gets_the_seeded_categories(tournament):
    rows = {c.key: c for c in tournament.event_categories.all()}
    assert {"match", "shift", "briefing", "lunch", "interview", "blocked", "soft", "info"} <= set(
        rows
    )
    assert rows["blocked"].default_scheduling == "avoid"
    assert rows["soft"].default_scheduling == "try"
    assert rows["info"].default_scheduling == "info"
    assert rows["lunch"].default_public and rows["interview"].default_public
    assert not rows["briefing"].default_public and not rows["shift"].default_public
    assert rows["briefing"].who == ["referees", "volunteers"]
    assert rows["interview"].who == ["teams", "mentors"] and rows["info"].who == []
    assert rows["briefing"].default_who["sections"][0] == {
        "kind": "referees",
        "discipline": "soccer",
        "all": True,
    }


def test_ensure_is_idempotent_and_keeps_edits(tournament):
    row = tournament.event_categories.get(key="interview")
    row.label = "Jury talk"
    row.save()
    cats.ensure(tournament)
    assert tournament.event_categories.get(key="interview").label == "Jury talk"
    assert tournament.event_categories.count() == len(cats.SEED)


def test_every_old_kind_maps_to_a_category(tournament):
    keys = set(tournament.event_categories.values_list("key", flat=True))
    assert set(TeamEvent.Kind.values) <= keys


def test_kind_is_the_first_category(tournament):
    event = make_event(tournament, kind="lunch")
    assert event.categories == ["lunch"]
    event.categories = ["ceremony", "lunch"]
    event.save()
    event.refresh_from_db()
    assert event.kind == "ceremony" and event.categories == ["ceremony", "lunch"]
    event.kind = "interview"
    event.save()
    event.refresh_from_db()
    assert event.categories == ["interview", "ceremony", "lunch"]


def test_label_follows_the_category(tournament):
    event = make_event(tournament, kind="interview")
    assert event.get_kind_display() == "Interview"
    row = tournament.event_categories.get(key="interview")
    row.label = "Jury talk"
    row.save()
    event = TeamEvent.objects.get(pk=event.pk)
    assert event.get_kind_display() == "Jury talk"


def test_other_tournaments_keep_their_own_categories(tournament):
    other = TournamentFactory()
    cats.add_category(tournament, "Jury walk")
    assert not other.event_categories.filter(label="Jury walk").exists()


def test_add_category_and_duplicates(tournament):
    row = cats.add_category(
        tournament,
        "Jury walk",
        colour="#aa0000",
        who=["teams", "bogus"],
        scheduling="try",
        public=True,
    )
    assert row.key == "jury_walk" and row.who == ["teams"]
    assert row.default_scheduling == "try" and row.default_public and row.colour == "#aa0000"
    with pytest.raises(cats.CategoryError):
        cats.add_category(tournament, "jury WALK")
    with pytest.raises(cats.CategoryError):
        cats.add_category(tournament, "  ")


def test_delete_unused_category_is_plain(tournament):
    row = cats.add_category(tournament, "Jury walk")
    assert cats.delete_category(row) == 0
    assert not EventCategory.objects.filter(pk=row.pk).exists()


def test_delete_with_events_needs_a_target_and_moves_them(tournament):
    event = make_event(tournament, kind="interview")
    row = tournament.event_categories.get(key="interview")
    ReminderRule.objects.create(
        tournament=tournament, category="interview", reminders=[{"before": 30}]
    )
    with pytest.raises(cats.CategoryError):
        cats.delete_category(row)
    target = tournament.event_categories.get(key="other")
    assert cats.delete_category(row, move_to=target) == 1
    event.refresh_from_db()
    assert event.kind == "other" and event.categories == ["other"]
    assert not ReminderRule.objects.filter(tournament=tournament, category="interview").exists()


def test_built_in_cannot_be_deleted(tournament):
    with pytest.raises(cats.CategoryError):
        cats.delete_category(tournament.event_categories.get(key="lunch"))


def test_categories_view_lists_counts_and_saves(host_client, tournament):
    make_event(tournament, kind="interview")
    make_event(tournament, kind="interview")
    response = host_client.get(url("event_categories", tournament))
    assert response.status_code == 200
    body = response.content.decode()
    assert "Referee briefing" in body and "Technical challenge" in body
    row = tournament.event_categories.get(key="interview")
    data = {
        f"label_{row.pk}": "Jury talk",
        f"auto_{row.pk}": "1",
        f"who_{row.pk}": ["teams", "mentors"],
        f"scheduling_{row.pk}": "try",
        f"public_{row.pk}": "1",
        "new_label": "Jury walk",
        "new_auto": "1",
        "new_who": ["referees"],
        "new_scheduling": "",
    }
    response = host_client.post(url("event_categories", tournament), data)
    assert response.status_code == 302
    row.refresh_from_db()
    assert row.label == "Jury talk" and row.who == ["teams", "mentors"]
    assert row.default_scheduling == "try" and row.default_public
    new = tournament.event_categories.get(key="jury_walk")
    assert new.who == ["referees"] and not new.default_public


def test_categories_page_lists_the_add_row_then_built_in_then_custom(host_client, tournament):
    cats.add_category(tournament, "Aardvark walk")
    body = host_client.get(url("event_categories", tournament)).content.decode()
    keys = re.findall(r'<tr id="category-(\w+)"', body)
    built_in = {c.key for c in tournament.event_categories.filter(built_in=True)}
    flags = [key in built_in for key in keys]
    # Every built-in row comes before every custom row, the new one too.
    assert flags == sorted(flags, reverse=True) and "aardvark_walk" in keys
    assert flags[0] and not flags[-1]
    # The add row is the first row of the table.
    assert body.index('name="new_label"') < body.index(f'id="category-{keys[0]}"')


def test_categories_view_shows_an_error_and_saves_nothing(host_client, tournament):
    row = tournament.event_categories.get(key="interview")
    response = host_client.post(url("event_categories", tournament), {f"label_{row.pk}": "Lunch"})
    assert response.status_code == 400 and b"already a category" in response.content
    row.refresh_from_db()
    assert row.label == "Interview"


def test_delete_view_asks_where_the_items_go(host_client, tournament):
    event = make_event(tournament, kind="interview")
    row = tournament.event_categories.get(key="interview")
    page = host_client.get(url("event_category_delete", tournament, pk=row.pk))
    assert (
        page.status_code == 200
        and b"1 calendar item" in page.content
        and b"Move them to" in page.content
    )
    refused = host_client.post(url("event_category_delete", tournament, pk=row.pk))
    assert refused.status_code == 400 and EventCategory.objects.filter(pk=row.pk).exists()
    other = tournament.event_categories.get(key="other")
    done = host_client.post(
        url("event_category_delete", tournament, pk=row.pk), {"move_to": other.pk}
    )
    assert done.status_code == 302
    event.refresh_from_db()
    assert event.kind == "other"


def test_the_event_form_offers_the_tournament_categories(host_client, tournament):
    cats.add_category(tournament, "Jury walk")
    page = host_client.get(url("team_event_create", tournament))
    assert b'value="jury_walk"' in page.content
    boxes = re.findall(rb'<input[^>]*name="categories"[^>]*>', page.content)
    assert boxes and not any(b'value="match"' in box for box in boxes)


def test_the_calendar_data_carries_the_colour_of_the_first_category(host_client, tournament):
    row = tournament.event_categories.get(key="interview")
    row.colour, row.label = "#112233", "Jury talk"
    row.save()
    event = make_event(tournament, kind="interview")
    assert event.pk
    response = host_client.get(url("calendar_data", tournament))
    row = next(e for e in response.json()["events"] if e["id"] == event.pk)
    assert row["colour"] == "#112233" and row["kindLabel"] == "Jury talk"
    assert row["categories"] == ["interview"]


# --- P-A1: audited, seeding logged, no writes on GET -------------------------------------------


def _entries(tournament, **filters):
    from auditlog.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(EventCategory),
        additional_data__tournament_id=tournament.pk,
        **filters,
    )


def test_a_new_tournament_logs_a_create_entry_per_seeded_row_marked_as_a_seed(tournament):
    from auditlog.models import LogEntry

    rows = EventCategory.objects.filter(tournament=tournament)
    created = _entries(tournament, action=LogEntry.Action.CREATE)
    assert created.count() == rows.count() == len(cats.SEED)
    assert {e.object_pk for e in created} == {str(r.pk) for r in rows}
    assert all(
        e.additional_data["source"] == "system" and e.additional_data["seed"] == "event_categories"
        for e in created
    )
    assert all(e.actor is None for e in created)


def test_ensure_logs_each_row_once_even_when_called_again(tournament):
    before = _entries(tournament).count()
    cats.ensure(tournament)
    assert _entries(tournament).count() == before


def test_an_edit_is_logged_as_an_update(host_client, tournament):
    from auditlog.models import LogEntry

    row = tournament.event_categories.get(key="interview")
    host_client.post(url("event_categories", tournament), {f"label_{row.pk}": "Jury talk"})
    assert _entries(tournament, action=LogEntry.Action.UPDATE, object_pk=str(row.pk)).exists()


def test_reading_never_writes(host_client, tournament, league):
    for row in EventCategory.objects.filter(tournament=tournament):
        row.delete()
    assert not EventCategory.objects.filter(tournament=tournament).exists()
    shown = cats.categories_of(tournament)
    assert [c.key for c in shown] == [s.key for s in cats.SEED] and all(c.pk is None for c in shown)
    for name in ("calendar", "event_categories", "team_event_create"):
        assert host_client.get(url(name, tournament)).status_code == 200
    assert host_client.get(url("calendar", tournament) + "?view=list").status_code == 200
    assert not EventCategory.objects.filter(tournament=tournament).exists()
    # A POST that changes categories stores the seed (and logs it).
    host_client.post(url("event_categories", tournament), {"new_label": "Jury walk"})
    assert EventCategory.objects.filter(tournament=tournament).count() == len(cats.SEED) + 1


def test_the_default_who_of_the_categories_page_round_trips():
    from core import audience as aud

    for ticks in ([], ["teams"], ["teams", "mentors"], ["referees"], ["referees", "volunteers"]):
        assert aud.to_who(aud.from_who(ticks)) == ticks
    only_mentors = aud.from_who(["mentors"])
    assert aud.to_who(only_mentors) == ["mentors"]
    assert only_mentors["sections"][0]["contacts"] == ["mentor"]
    assert all("leagues" not in s or s["leagues"] == [] for s in only_mentors["sections"])


def test_the_migration_writes_one_summary_entry_per_tournament():
    import importlib

    from django.apps import apps

    from core.tests.factories import TournamentFactory
    from tests.audit_guard import unlogged_writes

    other = TournamentFactory()
    for row in EventCategory.objects.filter(tournament=other):
        row.delete()
    migration = importlib.import_module("core.migrations.0050_eventcategory")
    # The migration's own bulk write is not an audited-model write: it records itself.
    with unlogged_writes("the data migration seeds categories and writes its own summary entry"):
        migration.seed_categories(apps, None)
    from auditlog.models import LogEntry

    entries = list(
        LogEntry.objects.filter(
            content_type__model="tournament",
            object_pk=str(other.pk),
            additional_data__migration="core.0050_eventcategory",
        )
    )
    assert len(entries) == 1 and "14 event categories added" in entries[0].additional_data["note"]
    assert EventCategory.objects.filter(tournament=other).count() == len(cats.SEED)
