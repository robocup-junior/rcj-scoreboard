"""P-P4: events are published through the calendar's pop-up, like matches."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, OutboundEmail, TeamEvent
from core.notifications import optin as optins
from core.team_events.service import publish_events
from core.tests import test_team_events_notify as base
from soccer.tests.factories import MatchFactory, StageFactory
from tests.calendar_tokens import with_tokens
from tests.helpers import publish_items, publish_keys

pytestmark = pytest.mark.django_db

world = base.world  # a notifying tournament with a league, a team and an opted-in contact


@pytest.fixture
def host_client(client, world):
    from tests.helpers import make_caller

    client.force_login(make_caller("host", world.tournament))
    return client


@pytest.fixture
def client_for(world):
    from django.test import Client

    from tests.helpers import make_caller

    def make(kind):
        c = Client()
        c.force_login(make_caller(kind, world.tournament))
        return c

    return make


def url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def preview(client, tournament, keys):
    return client.get(url("calendar_publish_preview", tournament), {"items": ",".join(keys)}).json()


def test_one_changed_event_goes_through_the_popup_and_mails_at_publish(host_client, world):
    row = base.make(world, published=False)
    # Draft: the preview calls it new, and publishing is one event.
    assert (
        preview(host_client, world.tournament, [f"event:{row.pk}"])["items"][0]["what"] == "is new"
    )
    done = publish_items(host_client, world.tournament, [("event", row.pk)])
    assert done.status_code == 200 and "1 calendar item(s)" in done.json()["message"]
    row.refresh_from_db()
    assert row.publish_state == "published"
    # Move it: the status line's "Publish the change" is the same pop-up.
    row.starts_at = row.starts_at.replace(hour=15)
    row.ends_at = row.ends_at.replace(hour=16)
    row.save()
    items = preview(host_client, world.tournament, [f"event:{row.pk}"])["items"]
    assert items[0]["what"].startswith("changed: moved") and items[0]["changed"]
    assert publish_items(host_client, world.tournament, [("event", row.pk)]).status_code == 200
    assert TeamEvent.objects.get(pk=row.pk).publish_state == "published"


def test_a_published_unchanged_event_is_not_listed(host_client, world):
    row = base.make(world, published=True)
    publish_events(world.tournament, [row])
    assert preview(host_client, world.tournament, [f"event:{row.pk}"])["items"] == []


def test_the_notice_buttons_work_on_event_keys(host_client, world):
    from core.notifications.models import NotifiedItemState
    from core.notifications.planner import plan_tournament

    row = base.make(world, published=True)
    publish_events(world.tournament, [row])
    plan_tournament(world.tournament, timezone.now())  # the people know the published state
    row = TeamEvent.objects.get(pk=row.pk)
    row.name = "Moved talk"
    row.save()
    done = publish_items(host_client, world.tournament, [("event", row.pk)], notice="none")
    assert done.status_code == 200
    states = NotifiedItemState.objects.filter(
        tournament=world.tournament, item_key=f"event:{row.pk}"
    )
    assert states.exists() and all(s.pending_since is None for s in states)
    assert all(s.notified_fp == s.current_fp for s in states)


def test_the_welcome_mail_is_queued_once_for_a_mix_of_matches_and_events(host_client, world):
    stage = StageFactory(league=world.league)
    match = MatchFactory(
        stage=stage, home_team=world.team, away_team=base.TeamFactory(league=world.league)
    )
    match.scheduled_start = base.at(10)
    match.save()
    row = base.make(world, published=False)
    assert NotificationOptIn.objects.filter(tournament=world.tournament).count() == 1
    done = publish_items(host_client, world.tournament, [("event", row.pk), ("match", match.pk)])
    assert done.status_code == 200, done.content
    assert OutboundEmail.objects.filter(kind=OutboundEmail.Kind.WELCOME).count() == 1
    # Again (nothing left to publish): no second welcome.
    publish_items(host_client, world.tournament, [("event", row.pk), ("match", match.pk)])
    assert OutboundEmail.objects.filter(kind=OutboundEmail.Kind.WELCOME).count() == 1
    assert optins.has_published_anything(world.tournament.pk)


def test_matches_alone_still_publish_as_before(host_client, world):
    stage = StageFactory(league=world.league)
    match = MatchFactory(
        stage=stage, home_team=world.team, away_team=base.TeamFactory(league=world.league)
    )
    match.scheduled_start = base.at(10)
    match.save()
    publish_url = url("calendar_publish", world.tournament)
    old = host_client.post(
        publish_url,
        json.dumps(
            with_tokens({"verb": "publish", "matches": [match.pk]}, host_client, publish_url)
        ),
        content_type="application/json",
    )
    assert old.status_code == 200 and "1 match(es)" in old.json()["message"]


def test_an_event_without_a_place_is_refused_with_the_words(host_client, world):
    row = base.make(world, published=False)
    row.fields.clear()
    row.save()
    refused = publish_items(host_client, world.tournament, [("event", row.pk)])
    assert refused.status_code == 400 and "no location or field" in refused.content.decode()


def test_nothing_selected_is_refused_and_a_committee_publishes_only_its_own(client_for, world):
    from core.tests.factories import LeagueFactory

    rescue = LeagueFactory(tournament=world.tournament, league_type="rescue", abbrev="RS")
    row = base.make(world, published=False)
    row.leagues.set([rescue])
    row.teams.clear()
    row.audience = {}
    row.save()
    committee = client_for("soccer.committee")
    got = publish_items(committee, world.tournament, [("event", row.pk)])
    assert got.status_code == 400  # a rescue-only event is not this committee's to publish
    assert TeamEvent.objects.get(pk=row.pk).publish_state == "draft"
    assert publish_items(committee, world.tournament, []).status_code == 400


def test_the_old_page_redirects_and_the_template_is_gone(host_client, world):
    base.make(world, published=False)
    response = host_client.get(url("team_event_publish", world.tournament))
    assert len(publish_keys(response)) == 1
    import subprocess

    out = subprocess.run(
        [
            "git",
            "grep",
            "-n",
            "publish_confirm",
            "--",
            "core",
            "templates",
            "tests",
            ":!core/tests/test_publish_events_popup.py",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.stdout.strip() == ""


def test_the_calendar_page_carries_the_popup_and_the_query_opens_it(host_client, world):
    row = base.make(world, published=False)
    html = host_client.get(
        url("calendar", world.tournament) + f"?publish=event:{row.pk}"
    ).content.decode()
    assert "cal2-publish" in html and "data-calendar-publish" in html
    from pathlib import Path

    js = Path("static/js/calendar_app.js").read_text()
    assert "get('publish')" in js and "openPublishPopup(picked())" in js
