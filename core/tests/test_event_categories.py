"""P-C2: event categories: the seed, the first category as the kind, the categories view."""

import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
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


def _entries(tournament, **filters):
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(EventCategory),
        additional_data__tournament_id=tournament.pk,
        **filters,
    )


def test_the_seed_the_first_category_as_the_kind_and_adding_and_deleting_categories(tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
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
    assert set(TeamEvent.Kind.values) <= set(rows)  # every old kind maps to a category
    # A new tournament logs a create entry per seeded row, marked as a seed; ensure logs none.
    created = _entries(tournament, action=LogEntry.Action.CREATE)
    assert created.count() == len(rows) == len(cats.SEED)
    assert {e.object_pk for e in created} == {str(r.pk) for r in rows.values()}
    assert all(
        e.additional_data["source"] == "system" and e.additional_data["seed"] == "event_categories"
        for e in created
    )
    assert all(e.actor is None for e in created)
    before = _entries(tournament).count()
    cats.ensure(tournament)
    assert _entries(tournament).count() == before

    # The kind is the first category.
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
    # Its label follows the category; ensure is idempotent and keeps edits.
    assert event.get_kind_display() == "Interview"
    row = tournament.event_categories.get(key="interview")
    row.label = "Jury talk"
    row.save()
    assert TeamEvent.objects.get(pk=event.pk).get_kind_display() == "Jury talk"
    cats.ensure(tournament)
    assert tournament.event_categories.get(key="interview").label == "Jury talk"
    assert tournament.event_categories.count() == len(cats.SEED)

    # Adding a category, duplicates, and other tournaments keeping their own.
    other = TournamentFactory()
    added = cats.add_category(
        tournament,
        "Jury walk",
        colour="#aa0000",
        who=["teams", "bogus"],
        scheduling="try",
        public=True,
    )
    assert not other.event_categories.filter(label="Jury walk").exists()
    assert added.key == "jury_walk" and added.who == ["teams"]
    assert added.default_scheduling == "try" and added.default_public and added.colour == "#aa0000"
    with pytest.raises(cats.CategoryError):
        cats.add_category(tournament, "jury WALK")
    with pytest.raises(cats.CategoryError):
        cats.add_category(tournament, "  ")
    # Deleting: an unused category plainly, a built-in never, one with events needs a target.
    assert cats.delete_category(added) == 0
    assert not EventCategory.objects.filter(pk=added.pk).exists()
    with pytest.raises(cats.CategoryError):
        cats.delete_category(tournament.event_categories.get(key="lunch"))
    ReminderRule.objects.create(
        tournament=tournament, category="interview", reminders=[{"before": 30}]
    )
    moved = make_event(tournament, kind="interview")
    with pytest.raises(cats.CategoryError):
        cats.delete_category(row)
    target = tournament.event_categories.get(key="other")
    assert cats.delete_category(row, move_to=target) == 2
    moved.refresh_from_db()
    assert moved.kind == "other" and moved.categories == ["other"]
    assert not ReminderRule.objects.filter(tournament=tournament, category="interview").exists()


def test_the_categories_view_lists_saves_deletes_and_feeds_the_event_form_and_calendar(
    host_client, tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    make_event(tournament, kind="interview")
    make_event(tournament, kind="interview")
    cats.add_category(tournament, "Aardvark walk")
    response = host_client.get(url("event_categories", tournament))
    assert response.status_code == 200
    body = response.content.decode()
    assert "Referee briefing" in body and "Technical challenge" in body
    # The add row is the first row of the table, then every built-in row, then the custom ones.
    keys = re.findall(r'<tr id="category-(\w+)"', body)
    built_in = {c.key for c in tournament.event_categories.filter(built_in=True)}
    flags = [key in built_in for key in keys]
    assert flags == sorted(flags, reverse=True) and "aardvark_walk" in keys
    assert flags[0] and not flags[-1]
    assert body.index('name="new_label"') < body.index(f'id="category-{keys[0]}"')
    # A label that is already a category is an error and saves nothing.
    row = tournament.event_categories.get(key="interview")
    response = host_client.post(url("event_categories", tournament), {f"label_{row.pk}": "Lunch"})
    assert response.status_code == 400 and b"already a category" in response.content
    row.refresh_from_db()
    assert row.label == "Interview"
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
    # A page somebody saved over since is refused and keeps what was typed.
    page = host_client.get(url("event_categories", tournament))
    lunch = tournament.event_categories.get(key="lunch")
    cats.add_category(tournament, "Another host's")
    draft = {
        "token": page.context["token"],
        f"label_{lunch.pk}": "Dinner",
        f"who_{lunch.pk}": ["referees"],
        "new_label": "Mine",
        "new_who": ["volunteers"],
    }
    refused = host_client.post(url("event_categories", tournament), draft)
    assert refused.status_code == 409 and refused.context["token"] == draft["token"]
    typed = next(r["c"] for r in refused.context["rows"] if r["c"].pk == lunch.pk)
    assert (typed.label, typed.who) == ("Dinner", ["referees"])
    assert 'name="new_who" value="volunteers" checked' in refused.content.decode()
    lunch.refresh_from_db()
    assert lunch.label == "Lunch" and not tournament.event_categories.filter(label="Mine").exists()
    # The edit is logged as an update.
    assert _entries(tournament, action=LogEntry.Action.UPDATE, object_pk=str(row.pk)).exists()
    # The event form offers the tournament's categories, never the match one.
    page = host_client.get(url("team_event_create", tournament))
    assert b'value="jury_walk"' in page.content
    boxes = re.findall(rb'<input[^>]*name="categories"[^>]*>', page.content)
    assert boxes and not any(b'value="match"' in box for box in boxes)
    # The calendar data carries the colour of the first category.
    briefing = tournament.event_categories.get(key="briefing")
    briefing.colour, briefing.label = "#112233", "Jury briefing"
    briefing.save()
    event = make_event(tournament, kind="briefing")
    response = host_client.get(url("calendar_data", tournament))
    shown = next(e for e in response.json()["events"] if e["id"] == event.pk)
    assert shown["colour"] == "#112233" and shown["kindLabel"] == "Jury briefing"
    assert shown["categories"] == ["briefing"]
    # The delete view asks where the items go.
    page = host_client.get(url("event_category_delete", tournament, pk=row.pk))
    assert (
        page.status_code == 200
        and b"2 calendar items" in page.content
        and b"Move them to" in page.content
    )
    refused = host_client.post(
        url("event_category_delete", tournament, pk=row.pk), {"move_to": "abc"}
    )
    assert refused.status_code == 400 and EventCategory.objects.filter(pk=row.pk).exists()
    other = tournament.event_categories.get(key="other")
    done = host_client.post(
        url("event_category_delete", tournament, pk=row.pk), {"move_to": other.pk}
    )
    assert done.status_code == 302
    assert set(TeamEvent.objects.filter(kind="interview")) == set()


@pytest.mark.sweep
def test_reading_never_writes(host_client, tournament, league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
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
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    from core import audience as aud

    for ticks in ([], ["teams"], ["teams", "mentors"], ["referees"], ["referees", "volunteers"]):
        assert aud.to_who(aud.from_who(ticks)) == ticks
    only_mentors = aud.from_who(["mentors"])
    assert aud.to_who(only_mentors) == ["mentors"]
    assert only_mentors["sections"][0]["contacts"] == ["mentor"]
    assert all("leagues" not in s or s["leagues"] == [] for s in only_mentors["sections"])
