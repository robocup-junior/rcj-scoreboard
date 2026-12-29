"""The publish bar and the per-stage publish to-do (P-P2: MAIL-D a, MAIL-22 b)."""

import datetime as dt

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.audience import empty
from core.fields.locations import room
from core.models import League, TeamEvent
from core.publish import bar as publish_bar
from core.scopes import staff_snapshot
from core.setup.todo import tournament_todo
from core.team_events.writes import publish_events
from core.tests.factories import LeagueFactory
from soccer.models import Match
from soccer.tests import publish_changes_helpers as _base
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from tests.facets import run_facets

world = _base.world  # the fixture of the publish tests
publish, resave = _base.publish, _base.resave

pytestmark = pytest.mark.django_db


def _page(client, w, name):
    return client.get(reverse(f"tournament:{name}", kwargs={"slug": w.t.slug})).content.decode()


def _moved_published(w):
    m = w.match(1, home_team=w.mine, away_team=w.rival)
    publish(w, m)
    resave(m, scheduled_start=m.scheduled_start + dt.timedelta(hours=2))
    return m


def facet_the_bar_shows_for_people_who_may_publish_links_the_calendar_and_clears_on_publish(
    host_client, client_for, world, host
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    # A never published match is not a change.
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")
    publish(world, m)
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")  # nothing waits
    resave(m, scheduled_start=m.scheduled_start + dt.timedelta(hours=2))
    for page in ("dashboard", "calendar"):
        html = _page(host_client, world, page)
        assert "data-publish-bar" in html and "1 change not published" in html, page
    # The bar is for people who may publish only.
    assert "data-publish-bar" not in _page(Client(), world, "dashboard")
    assert "data-publish-bar" not in _page(client_for("soccer.inspector"), world, "dashboard")

    # It links the most urgent item and the review to the calendar. The context processors run for
    # the page only, not again for the bar: they look for pending toasts once per run.
    with CaptureQueriesContext(connection) as queries:
        html = _page(host_client, world, "dashboard")
    assert sum("core_pendingtoast" in q["sql"] for q in queries) == 1
    calendar = reverse("tournament:calendar", kwargs={"slug": world.t.slug})
    review = f"{calendar}?review=1&amp;focus=match%3A{m.pk}"
    assert "data-publish-bar-newest" in html and "newest came in" in html
    urgent = html.split("data-publish-bar-urgent>")[1].split("</span>")[0]
    assert f'<a href="{review}">01, Thu 16:00 UTC</a>' in urgent
    assert f'href="{review}">Review on the calendar</a>' in html

    # The stage to-do says how many and clears after publishing.
    staff = staff_snapshot(host, world.t)

    def titles():
        items = [i for v in tournament_todo(world.t, staff=staff).values() for i in v]
        return [i for i in items if i.step == "publish_changes"]

    (item,) = titles()
    assert item.title == "Publish 1 change in SO · Swiss"
    assert item.url.endswith(f"/calendar/?stage={world.stage.pk}")
    publish(world, m)  # Publish: copies the working values over
    assert titles() == []
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")


def facet_the_bar_names_the_most_urgent_and_the_newest_change_and_skips_called_off_matches(world):
    late = _moved_published(world)  # 01, now at 16:00
    soon = world.match(2, home_team=world.mine, away_team=world.third)  # 02 at 15:00
    publish(world, soon)
    resave(soon, field=world.t5)
    soon.refresh_from_db()
    late.refresh_from_db()

    def bar(now):
        return publish_bar.build(world.t, [world.league.pk], now=now)

    close = bar(soon.scheduled_start - dt.timedelta(minutes=15))
    assert close.changes_by_stage == {world.stage.pk: 2}
    assert close.urgent.key == f"match:{soon.pk}" and close.urgent_minutes == 15
    assert close.urgent_text == "02, Thu 15:00 UTC (starts in 15 min)"
    # Outside the short-notice warning time it is still named, without the countdown.
    early = bar(soon.scheduled_start - dt.timedelta(hours=3))
    assert early.urgent.key == f"match:{soon.pk}" and early.urgent_minutes is None
    assert early.urgent_text == "02, Thu 15:00 UTC"
    # Once both started, the one that started last.
    assert bar(late.scheduled_start + dt.timedelta(minutes=5)).urgent.key == f"match:{late.pk}"
    # The bar says when the newest change came in.
    assert soon.updated_at > late.updated_at
    now = soon.updated_at + dt.timedelta(minutes=9)
    newest = bar(now)
    assert newest.newest == soon.updated_at
    assert newest.newest_text == f"newest came in 9 min ago ({soon.updated_at:%a %H:%M} UTC)"
    assert [publish_bar.ago(dt.timedelta(minutes=m)) for m in (0, 59, 61, 60 * 49)] == [
        "just now",
        "59 min ago",
        "1 h ago",
        "2 days ago",
    ]

    # A called off match counts but is never the most urgent: the calendar does not draw it.
    resave(soon, status=Match.Status.CANCELLED)
    now = soon.scheduled_start - dt.timedelta(hours=1)
    called_off = bar(now)
    assert called_off.changes == 2 and called_off.urgent.key == f"match:{late.pk}"
    publish(world, late)
    alone = bar(now)
    assert alone.changes == 1 and alone.urgent is None
    assert "focus" not in alone.review_url

    # Assigning a referee does not save the match: the bar dates the change by the referee.
    other = world.match(3, home_team=world.rival, away_team=world.third)
    publish(world, other)
    seat = MatchRefereeFactory(match=other, referee=RefereeFactory(tournament=world.t))
    Match.objects.filter(pk=other.pk).update(updated_at=seat.assigned_at - dt.timedelta(hours=5))
    with_seat = bar(seat.assigned_at + dt.timedelta(minutes=3))
    assert with_seat.changes == 2 and with_seat.newest == seat.assigned_at
    assert with_seat.newest_text.startswith("newest came in 3 min ago")


def facet_events_count_with_the_real_publish_state_for_a_committee_and_a_host(world, host):
    """P-C19 is forward at step 8: drafts and published events changed since are counted; a draft
    that was called off, or names people only, is never the most urgent."""

    def event(name, leagues=None, **extra):
        row = TeamEvent.objects.create(
            tournament=world.t,
            name=name,
            starts_at=dt.datetime(2030, 3, 14, 12, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 14, 13, tzinfo=dt.UTC),
            **extra,
        )
        if leagues is not None:
            row.leagues.set(leagues)
        return row

    # As on the calendar (``publishable``): a host every event; anyone else the events that
    # touch one of their leagues, never one for the whole competition.
    rescue = LeagueFactory(tournament=world.t, league_type=League.Type.RESCUE)
    ours = event("Soccer briefing", [world.league])
    event("Rescue briefing", [rescue])
    event("Opening", [])
    committee = publish_bar.build(world.t, [world.league.pk], events_ok=True)
    assert committee.draft_events == 1 and committee.urgent.key == f"event:{ours.pk}"
    host_bar = publish_bar.build(world.t, [world.league.pk], events_ok=True, host=True)
    assert host_bar.draft_events == 3

    draft = event("Draft")
    event("Called off", status=TeamEvent.Status.CANCELLED)
    moved, kept = event("Moved"), event("Kept")
    for row in (moved, kept):
        row.fields.set([room(world.t, "Room B")])
    publish_events(world.t, [moved, kept])
    moved.refresh_from_db()
    moved.fields.set([room(world.t, "Room C")])
    moved.starts_at = dt.datetime(2030, 3, 14, 11, tzinfo=dt.UTC)
    moved.save()
    bar = publish_bar.build(world.t, [world.league.pk], events_ok=True, host=True)
    assert (bar.draft_events, bar.changed_events) == (4, 1)
    assert bar.parts == ["1 change not published", "4 calendar items not published"]
    # Calendar items are urgent items too: the changed one starts first.
    assert bar.urgent.key == f"event:{moved.pk}" and bar.urgent_text == "Moved, Thu 11:00 UTC"
    for row in (draft, ours):
        row.refresh_from_db()
    assert bar.newest == max(draft.updated_at, moved.updated_at)

    # A draft for named people only counts but is never the most urgent.
    event("Interview", audience={**empty(), "people": [host.pk]})
    named = publish_bar.build(world.t, [world.league.pk], events_ok=True, host=True)
    assert named.draft_events == 5 and named.urgent.key == f"event:{moved.pk}"


def test_the_publish_bar(public_tournament, client, host_client, client_for, world, host):
    """The publish bar: one world per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_the_bar_shows_for_people_who_may_publish_links_the_calendar_and_clears_on_publish,
        facet_the_bar_names_the_most_urgent_and_the_newest_change_and_skips_called_off_matches,
        facet_events_count_with_the_real_publish_state_for_a_committee_and_a_host,
    )
