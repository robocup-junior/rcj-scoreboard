"""The publish bar and the per-stage publish to-do (P-P2: MAIL-D a, MAIL-22 b)."""

import datetime as dt

import pytest
from django.test import Client
from django.urls import reverse

from core.publish import bar as publish_bar
from core.setup.todo import tournament_todo
from soccer.tests import publish_changes_helpers as _base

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


def test_the_bar_is_absent_when_nothing_waits_and_shows_the_count_when_something_does(
    host_client, world
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")
    resave(m, scheduled_start=m.scheduled_start + dt.timedelta(hours=2))
    for page in ("dashboard", "calendar"):
        html = _page(host_client, world, page)
        assert "data-publish-bar" in html and "1 change not published" in html, page


def test_a_never_published_match_is_not_a_change(host_client, world):
    world.match(1, home_team=world.mine, away_team=world.rival)
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")


def test_the_bar_is_for_people_who_may_publish_only(host_client, client_for, world):
    _moved_published(world)
    assert "data-publish-bar" in _page(host_client, world, "dashboard")
    assert "data-publish-bar" not in _page(Client(), world, "dashboard")
    assert "data-publish-bar" not in _page(client_for("soccer.inspector"), world, "dashboard")


def test_the_most_urgent_change_is_the_one_starting_soonest_with_its_minutes_when_close(world):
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


def test_the_bar_says_when_the_newest_change_came_in(world):
    first = _moved_published(world)
    second = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, second)
    resave(second, field=world.t5)
    first.refresh_from_db()
    second.refresh_from_db()
    assert second.updated_at > first.updated_at
    now = second.updated_at + dt.timedelta(minutes=9)
    bar = publish_bar.build(world.t, [world.league.pk], now=now)
    assert bar.newest == second.updated_at
    assert bar.newest_text == f"newest came in 9 min ago ({second.updated_at:%a %H:%M} UTC)"
    assert [publish_bar.ago(dt.timedelta(minutes=m)) for m in (0, 59, 61, 60 * 49)] == [
        "just now",
        "59 min ago",
        "1 h ago",
        "2 days ago",
    ]


def test_a_new_referee_is_the_newest_change_of_its_match(world):
    """Assigning a referee does not save the match: the bar dates the change by the referee."""
    from soccer.models import Match
    from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    seat = MatchRefereeFactory(match=m, referee=RefereeFactory(tournament=world.t))
    Match.objects.filter(pk=m.pk).update(updated_at=seat.assigned_at - dt.timedelta(hours=5))
    now = seat.assigned_at + dt.timedelta(minutes=3)
    bar = publish_bar.build(world.t, [world.league.pk], now=now)
    assert bar.changes == 1 and bar.newest == seat.assigned_at
    assert bar.newest_text.startswith("newest came in 3 min ago")


def test_a_called_off_match_counts_but_is_never_the_most_urgent(world):
    """The calendar does not draw a cancelled match, so the bar cannot point at it there."""
    from soccer.models import Match

    moved = _moved_published(world)  # 01, now at 16:00
    off = world.match(2, home_team=world.mine, away_team=world.third)  # 02 at 15:00
    publish(world, off)
    resave(off, status=Match.Status.CANCELLED)
    now = off.scheduled_start - dt.timedelta(hours=1)
    bar = publish_bar.build(world.t, [world.league.pk], now=now)
    assert bar.changes == 2 and bar.urgent.key == f"match:{moved.pk}"
    publish(world, moved)
    alone = publish_bar.build(world.t, [world.league.pk], now=now)
    assert alone.changes == 1 and alone.urgent is None
    assert "focus" not in alone.review_url


def test_the_bar_links_the_most_urgent_item_and_review_to_the_calendar_and_goes_away(
    host_client, world
):
    m = _moved_published(world)
    html = _page(host_client, world, "dashboard")
    calendar = reverse("tournament:calendar", kwargs={"slug": world.t.slug})
    review = f"{calendar}?review=1&amp;focus=match%3A{m.pk}"
    assert "data-publish-bar-newest" in html and "newest came in" in html
    urgent = html.split("data-publish-bar-urgent>")[1].split("</span>")[0]
    assert f'<a href="{review}">01, Thu 16:00 UTC</a>' in urgent
    assert f'href="{review}">Review on the calendar</a>' in html
    publish(world, m)
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")


def test_the_stage_to_do_says_how_many_and_clears_after_publishing(world, host):
    from core.scopes import staff_snapshot

    m = _moved_published(world)
    staff = staff_snapshot(host, world.t)

    def titles():
        items = [i for v in tournament_todo(world.t, staff=staff).values() for i in v]
        return [i for i in items if i.step == "publish_changes"]

    (item,) = titles()
    assert item.title == "Publish 1 change in SO · Swiss"
    assert item.url.endswith(f"/calendar/?stage={world.stage.pk}")
    publish(world, m)  # Publish: copies the working values over
    assert titles() == []


def test_events_count_with_the_real_publish_state(world):
    """P-C19 is forward at step 8: drafts and published events changed since are counted; a
    draft that was called off is not."""
    from core.fields.locations import room
    from core.models import TeamEvent
    from core.team_events.writes import publish_events

    def event(name, **extra):
        row = TeamEvent.objects.create(
            tournament=world.t,
            name=name,
            starts_at=dt.datetime(2030, 3, 14, 12, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 14, 13, tzinfo=dt.UTC),
            **extra,
        )
        row.fields.set([room(world.t, "Room B")])
        return row

    draft = event("Draft")
    event("Called off", status=TeamEvent.Status.CANCELLED)
    moved, kept = event("Moved"), event("Kept")
    publish_events(world.t, [moved, kept])
    moved.refresh_from_db()
    moved.fields.set([room(world.t, "Room C")])
    moved.starts_at = dt.datetime(2030, 3, 14, 11, tzinfo=dt.UTC)
    moved.save()
    bar = publish_bar.build(world.t, [world.league.pk], events_ok=True, host=True)
    assert (bar.draft_events, bar.changed_events) == (1, 1)
    assert bar.parts == ["1 change not published", "1 calendar item not published"]
    # Calendar items are urgent items too: the changed one starts first.
    assert bar.urgent.key == f"event:{moved.pk}" and bar.urgent_text == "Moved, Thu 11:00 UTC"
    draft.refresh_from_db()
    assert bar.newest == max(draft.updated_at, moved.updated_at)


def test_a_committee_gets_only_the_events_it_may_publish(world):
    """As on the calendar (TeamEventsFeed ``publishable``): a host every event; anyone else the
    events that touch one of their leagues, never one for the whole competition."""
    from core.models import League, TeamEvent
    from core.tests.factories import LeagueFactory

    rescue = LeagueFactory(tournament=world.t, league_type=League.Type.RESCUE)

    def event(name, leagues):
        row = TeamEvent.objects.create(
            tournament=world.t,
            name=name,
            starts_at=dt.datetime(2030, 3, 14, 12, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 14, 13, tzinfo=dt.UTC),
        )
        row.leagues.set(leagues)
        return row

    ours = event("Soccer briefing", [world.league])
    event("Rescue briefing", [rescue])
    event("Opening", [])
    committee = publish_bar.build(world.t, [world.league.pk], events_ok=True)
    assert committee.draft_events == 1 and committee.urgent.key == f"event:{ours.pk}"
    host = publish_bar.build(world.t, [world.league.pk], events_ok=True, host=True)
    assert host.draft_events == 3


def test_a_draft_for_named_people_only_counts_but_is_never_the_most_urgent(world, host):
    """The calendar draws no item whose audience names people only, so the bar cannot point at
    it there."""
    from core.audience import empty
    from core.models import TeamEvent

    TeamEvent.objects.create(
        tournament=world.t,
        name="Interview",
        starts_at=dt.datetime(2030, 3, 14, 12, tzinfo=dt.UTC),
        ends_at=dt.datetime(2030, 3, 14, 13, tzinfo=dt.UTC),
        audience={**empty(), "people": [host.pk]},
    )
    bar = publish_bar.build(world.t, [world.league.pk], events_ok=True, host=True)
    assert bar.draft_events == 1 and bar.urgent is None
    assert "focus" not in bar.review_url
