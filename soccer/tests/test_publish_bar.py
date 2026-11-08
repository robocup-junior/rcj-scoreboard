"""The publish bar and the per-stage publish to-do (P-P2: MAIL-D a, MAIL-22 b)."""

import datetime as dt
import sys
import types

import pytest
from django.test import Client
from django.urls import reverse

from core import publish_bar, publish_items
from core.todo import tournament_todo
from soccer.tests import test_publish_changes as _base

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


@pytest.mark.parametrize("name", ["documents:hub", "cabinet:browse", "surveys:list"])
def test_the_bar_shows_on_the_documents_cabinet_and_surveys_pages(host_client, world, name):
    _moved_published(world)
    html = host_client.get(reverse(name, kwargs={"slug": world.t.slug})).content.decode()
    assert "data-publish-bar" in html


def test_a_never_published_match_is_not_a_change(host_client, world):
    world.match(1, home_team=world.mine, away_team=world.rival)
    assert "data-publish-bar" not in _page(host_client, world, "dashboard")


def test_the_bar_is_for_people_who_may_publish_only(host_client, client_for, world):
    _moved_published(world)
    assert "data-publish-bar" in _page(host_client, world, "dashboard")
    assert "data-publish-bar" not in _page(Client(), world, "dashboard")
    assert "data-publish-bar" not in _page(client_for("soccer.scorekeeper"), world, "dashboard")


def test_the_most_urgent_change_names_the_match_starting_within_the_warning_time(world):
    m = _moved_published(world)
    m.refresh_from_db()
    now = m.scheduled_start - dt.timedelta(minutes=35)
    by_stage, urgent = publish_bar.match_changes(world.t, [world.league.pk], now=now)
    assert by_stage == {world.stage.pk: 1} and urgent == (35, "01")
    _, none = publish_bar.match_changes(
        world.t, [world.league.pk], now=m.scheduled_start - dt.timedelta(minutes=61)
    )
    assert none is None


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


def test_events_come_through_the_publish_state_seam(world, monkeypatch):
    # Before P-C19 the module is absent: nothing is counted, nothing breaks.
    monkeypatch.delitem(sys.modules, "core.publish_state", raising=False)
    assert publish_items.event_counts(world.t) == (0, 0)
    # The shape PLAN-WAVE2 / E-page13 define: state(item) -> "draft" | "published" | "changed".
    fake = types.ModuleType("core.publish_state")
    fake.state = lambda item: {"a": "draft", "b": "draft", "c": "changed"}[item.name]
    monkeypatch.setitem(sys.modules, "core.publish_state", fake)
    from core.models import TeamEvent

    for name in "abc":
        TeamEvent.objects.create(
            tournament=world.t,
            name=name,
            starts_at=dt.datetime(2030, 3, 14, 12, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 14, 13, tzinfo=dt.UTC),
        )
    assert publish_items.event_counts(world.t) == (2, 1)
    bar = publish_bar.PublishBar(changes=3, draft_events=2)
    assert bar.parts == ["3 changes not published", "2 draft calendar items"]


def test_events_count_with_the_real_publish_state(world):
    """P-C19 is forward at step 8: drafts and published events changed since are counted; a
    draft that was called off is not."""
    from core.models import TeamEvent
    from core.team_events import publish_events

    def event(name, **extra):
        return TeamEvent.objects.create(
            tournament=world.t,
            name=name,
            place="Room B",
            starts_at=dt.datetime(2030, 3, 14, 12, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 14, 13, tzinfo=dt.UTC),
            **extra,
        )

    event("Draft")
    event("Called off", status=TeamEvent.Status.CANCELLED)
    moved, kept = event("Moved"), event("Kept")
    publish_events(world.t, [moved, kept])
    moved.refresh_from_db()
    moved.place = "Room C"
    moved.save()
    assert publish_items.event_counts(world.t) == (1, 1)
