"""P-P4: events are published through the calendar's pop-up, like matches."""

import datetime as dt
import json
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, OutboundEmail, TeamEvent
from core.notifications import optin as optins
from core.team_events.display import events_for_team
from core.team_events.writes import publish_events, set_cancelled
from core.tests import team_events_notify_helpers as base
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.tests.factories import MatchFactory, StageFactory
from tests.calendar_tokens import with_tokens
from tests.helpers import make_caller, publish_items

pytestmark = pytest.mark.django_db

world = base.world  # a notifying tournament with a league, a team and an opted-in contact


@pytest.fixture
def host_client(client, world):

    client.force_login(make_caller("host", world.tournament))
    return client


@pytest.fixture
def client_for(world):
    from django.test import Client

    def make(kind):
        c = Client()
        c.force_login(make_caller(kind, world.tournament))
        return c

    return make


def url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def preview(client, tournament, keys):
    return client.get(url("calendar_publish_preview", tournament), {"items": ",".join(keys)}).json()


def team_events_url(t, name, **kw):
    return reverse("tournament:" + name, kwargs={"slug": t.slug, **kw})


def _cal_data(client, tournament):
    html = client.get(team_events_url(tournament, "calendar")).content.decode()
    return json.loads(
        re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', html, re.S)[1]
    )


def test_events_publish_through_the_popup_and_notify(host_client, world):
    """Matches and events publish together: one welcome mail, the popup previews and publishes a
    changed event, the notice buttons settle event keys. One world, many publishes."""
    from core.notifications.models import NotifiedItemState
    from core.notifications.planner import plan_tournament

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
    # A published, unchanged event is not listed in the preview.
    assert preview(host_client, world.tournament, [f"event:{row.pk}"])["items"] == []

    # Draft: the preview calls it new, and publishing is one event.
    draft = base.make(world, published=False)
    assert (
        preview(host_client, world.tournament, [f"event:{draft.pk}"])["items"][0]["what"]
        == "is new"
    )
    done = publish_items(host_client, world.tournament, [("event", draft.pk)])
    assert done.status_code == 200 and "1 calendar item(s)" in done.json()["message"]
    draft.refresh_from_db()
    assert draft.publish_state == "published"
    # Move it: the status line's "Publish the change" is the same pop-up.
    draft.starts_at = draft.starts_at.replace(hour=15)
    draft.ends_at = draft.ends_at.replace(hour=16)
    draft.save()
    items = preview(host_client, world.tournament, [f"event:{draft.pk}"])["items"]
    assert items[0]["what"].startswith("changed: moved") and items[0]["changed"]
    assert publish_items(host_client, world.tournament, [("event", draft.pk)]).status_code == 200
    assert TeamEvent.objects.get(pk=draft.pk).publish_state == "published"

    # The notice buttons work on event keys.
    plan_tournament(world.tournament, timezone.now())  # the people know the published state
    draft = TeamEvent.objects.get(pk=draft.pk)
    draft.name = "Moved talk"
    draft.save()
    done = publish_items(host_client, world.tournament, [("event", draft.pk)], notice="none")
    assert done.status_code == 200
    states = NotifiedItemState.objects.filter(
        tournament=world.tournament, item_key=f"event:{draft.pk}"
    )
    assert states.exists() and all(s.pending_since is None for s in states)
    assert all(s.notified_fp == s.current_fp for s in states)

    # Matches alone still publish as before.
    match2 = MatchFactory(
        stage=stage, home_team=world.team, away_team=base.TeamFactory(league=world.league)
    )
    match2.scheduled_start = base.at(11)
    match2.save()
    publish_url = url("calendar_publish", world.tournament)
    old = host_client.post(
        publish_url,
        json.dumps(
            with_tokens({"verb": "publish", "matches": [match2.pk]}, host_client, publish_url)
        ),
        content_type="application/json",
    )
    assert old.status_code == 200 and "1 match(es)" in old.json()["message"]


def test_the_plain_publish_page_is_scoped_and_refuses_stale_items(host_client, client_for, world):
    """The no-JS fallback (?plain=1): scoped to the items asked for, 409 on anything stale."""
    from soccer.publish.snapshot import INTERNAL

    publish_page = team_events_url(world.tournament, "team_event_publish")
    event = base.make(world, published=False)
    other = base.make(world, published=False)
    response = host_client.get(publish_page, {"plain": "1", "items": f"event:{event.pk}"})
    assert response.status_code == 200
    assert event.name in response.content.decode()
    response = host_client.post(
        publish_page + f"?plain=1&items=event:{event.pk}",
        {"ids": [event.pk], f"event_token_{event.pk}": event.updated_at.isoformat()},
    )
    assert response.status_code == 302
    event.refresh_from_db()
    other.refresh_from_db()
    assert event.publish_state == "published"
    assert other.publish_state == "draft"

    # A stale event token is refused.
    target = publish_page + f"?plain=1&items=event:{other.pk}"
    before = other.updated_at.isoformat()
    assert host_client.get(target).status_code == 200
    other.name = "Changed since preview"
    other.save()
    response = host_client.post(target, {"ids": [other.pk], f"event_token_{other.pk}": before})
    other.refresh_from_db()
    assert response.status_code == 409
    assert other.publish_state == "draft"

    # A match deep link publishes only that match.
    stage = StageFactory(league=world.league)
    match = MatchFactory(stage=stage, home_team=world.team, visibility=INTERNAL)
    sibling = MatchFactory(stage=stage, home_team=world.team, visibility=INTERNAL)
    calendar = host_client.get(
        team_events_url(world.tournament, "calendar"), {"publish": f"match:{match.pk}"}
    )
    assert f"?plain=1&amp;items=match%3A{match.pk}" in calendar.content.decode()
    target = publish_page + f"?plain=1&items=match:{match.pk}"
    response = host_client.get(target)
    assert response.status_code == 200
    assert match.code in response.content.decode()
    response = host_client.post(
        target, {"match_ids": [match.pk], f"match_token_{match.pk}": match.version}
    )
    assert response.status_code == 302
    match.refresh_from_db()
    sibling.refresh_from_db()
    assert match.visibility != INTERNAL
    assert sibling.visibility == INTERNAL

    # One stale match refuses the whole mixed fallback.
    mixed_event = base.make(world, published=False)
    stale = MatchFactory(stage=stage, visibility="internal")
    target = publish_page + f"?plain=1&items=event:{mixed_event.pk},match:{stale.pk}"
    response = host_client.get(target)
    assert response.status_code == 200
    assert f'name="event_token_{mixed_event.pk}"' in response.content.decode()
    assert f'name="match_token_{stale.pk}"' in response.content.decode()
    old_version = stale.version
    stale.version += 1
    stale.save(update_fields=["version"])
    response = host_client.post(
        target,
        {
            "ids": [mixed_event.pk],
            "match_ids": [stale.pk],
            f"event_token_{mixed_event.pk}": mixed_event.updated_at.isoformat(),
            f"match_token_{stale.pk}": old_version,
        },
    )
    assert response.status_code == 409
    mixed_event.refresh_from_db()
    stale.refresh_from_db()
    assert mixed_event.publish_state == "draft"
    assert stale.visibility == "internal"

    # The fallback does not cross tournaments.
    foreign = MatchFactory(stage=StageFactory(league=LeagueFactory()), visibility="internal")
    committee = client_for("soccer.committee")
    target = publish_page + f"?plain=1&items=match:{foreign.pk}"
    assert foreign.code not in committee.get(target).content.decode()
    response = committee.post(
        target, {"match_ids": [foreign.pk], f"match_token_{foreign.pk}": foreign.version}
    )
    assert response.status_code == 409
    foreign.refresh_from_db()
    assert foreign.visibility == "internal"


def test_publish_scope_follows_the_callers_leagues_and_the_audience(client_for, world):
    from core.calendar.feed import FeedContext
    from core.roles import Cap
    from core.team_events.feed import TeamEventsFeed
    from core.team_events.service import event_league_ids, scope_league_ids

    # Nothing selected is refused; a committee publishes only its own league's events.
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

    # Publishable follows the league the staff may edit.
    other = LeagueFactory(tournament=world.tournament, league_type="soccer")
    event = base.make(world, published=False)
    event.teams.set([TeamFactory(league=other)])

    class Staff:
        def caps(self, league=None):
            if league is None:
                return set()
            return (
                {Cap.SCHEDULE_VIEW, Cap.SCHEDULE_EDIT}
                if league.pk == world.league.pk
                else {Cap.SCHEDULE_VIEW}
            )

    ctx = FeedContext(
        tournament=world.tournament,
        staff=Staff(),
        visible_leagues=[world.league, other],
        all_leagues=[world.league, other],
    )
    result = next(item for item in TeamEventsFeed().items(ctx) if item["id"] == event.pk)
    assert result["edit"] is True
    assert result["publishable"] is False

    # The cached publish scope keeps people-only distinct from everyone.
    event.teams.clear()
    event.audience = {"people": {"referees": [123]}}
    event.save()
    leagues = [world.league]
    assert scope_league_ids(event, leagues) is None
    assert event_league_ids(event) == set()
    assert event_league_ids(event, leagues=leagues, team_league_ids=set()) == set()
    event.audience = {"everyone": True}
    assert event_league_ids(event) == set(world.tournament.leagues.values_list("pk", flat=True))
    assert event_league_ids(event, leagues=leagues, team_league_ids=set()) == {world.league.pk}


def test_a_cancelled_published_event_stays_publishable_and_its_status_is_right(host_client, world):
    """Three events through cancel and reinstate, each with page loads and command posts."""
    event = base.make(world, published=False)
    publish_events(world.tournament, [event])
    event = set_cancelled(world.tournament, event, cancelled=True)
    html = host_client.get(
        team_events_url(world.tournament, "calendar"), {"publish": f"event:{event.pk}"}
    ).content.decode()
    data = json.loads(
        re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', html, re.S)[1]
    )
    item = next(item for item in data["events"] if item["id"] == event.pk)
    assert item["edit"] is False  # not draggable
    assert item["publishable"] is True
    assert f"?plain=1&amp;items=event%3A{event.pk}" in html, re.findall(
        r".{0,70}plain=1.{0,100}", html
    )
    assert events_for_team(world.team, public=False)[0].status != "cancelled"
    changed = preview(host_client, world.tournament, [f"event:{event.pk}"])
    assert changed["items"][0]["changed"] is True
    edit = host_client.get(
        team_events_url(world.tournament, "team_event_edit", pk=event.pk)
    ).content.decode()
    assert "Teams see it as cancelled" not in edit
    assert "Publish the change" in edit

    # Cancel and reinstate keep an accurate discard (command state).
    renamed = base.make(world, published=False)
    publish_events(world.tournament, [renamed])
    renamed.refresh_from_db()
    renamed.name = "Renamed before cancellation"
    renamed.save()
    for verb in ("team_event_cancel", "team_event_reinstate"):
        result = host_client.post(
            team_events_url(world.tournament, verb, pk=renamed.pk),
            json.dumps({"token": renamed.updated_at.isoformat()}),
            content_type="application/json",
        )
        assert result.status_code == 200
        status = result.json()["state"]["status_html"]
        assert "Reset to published version" in status
        assert "renamed" in status
        if verb == "team_event_cancel":
            assert "cancelled" in status
        renamed.refresh_from_db()

    # The cancelled marker is right on the page and in the command's update.
    draft = base.make(world, published=False)
    edit = team_events_url(world.tournament, "team_event_edit", pk=draft.pk)
    assert "<span data-status-cancelled hidden>" in host_client.get(edit).content.decode()
    for verb, marker in (
        ("team_event_cancel", "<span data-status-cancelled>"),
        ("team_event_reinstate", "<span data-status-cancelled hidden>"),
    ):
        response = host_client.post(
            team_events_url(world.tournament, verb, pk=draft.pk),
            json.dumps({"token": draft.updated_at.isoformat()}),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert marker in response.json()["state"]["status_html"]
        draft.refresh_from_db()
        assert marker in host_client.get(edit).content.decode()


def test_cancelled_drafts_cannot_be_published_but_published_cancellations_can(
    host_client, client_for, world
):
    """One cancelled draft refused on every route (calendar, preview, fallback, popup, committee, service, mixed)."""
    from core.team_events.service import TeamEventError

    draft = base.make(world, published=False)
    draft = set_cancelled(world.tournament, draft, cancelled=True)
    data = _cal_data(host_client, world.tournament)
    assert next(row for row in data["events"] if row["id"] == draft.pk)["publishable"] is False
    assert preview(host_client, world.tournament, [f"event:{draft.pk}"])["items"] == []
    fallback = host_client.get(
        team_events_url(world.tournament, "team_event_publish"),
        {"plain": "1", "items": f"event:{draft.pk}"},
    )
    assert f'name="ids" value="{draft.pk}"' not in fallback.content.decode()
    assert publish_items(host_client, world.tournament, [("event", draft.pk)]).status_code == 400
    draft.refresh_from_db()
    assert draft.published_at is None
    # A committee cannot publish it either.
    committee = client_for("soccer.committee")
    assert publish_items(committee, world.tournament, [("event", draft.pk)]).status_code == 400

    live = base.make(world, published=False)
    publish_events(world.tournament, [live])
    live = set_cancelled(world.tournament, live, cancelled=True)
    assert preview(host_client, world.tournament, [f"event:{live.pk}"])["items"]
    assert publish_items(host_client, world.tournament, [("event", live.pk)]).status_code == 200
    live.refresh_from_db()
    assert live.published_snapshot["status"] == "cancelled"

    # The service refuses the whole batch, not a part of it.
    valid = base.make(world, published=False)
    with pytest.raises(TeamEventError, match="cancelled draft"):
        publish_events(world.tournament, [valid, draft])
    valid.refresh_from_db()
    assert valid.published_at is None

    # In a mixed publish a cancelled draft refuses every item (409 for a stale token, else 400).
    match = MatchFactory(stage=StageFactory(league=world.league), visibility="internal")
    for stale in (True, False):
        token = draft.updated_at.isoformat()
        older = (draft.updated_at - dt.timedelta(seconds=1)).isoformat()
        body = {
            "verb": "publish",
            "items": [{"kind": "event", "id": draft.pk}, {"kind": "match", "id": match.pk}],
            "tokens": {
                f"event:{draft.pk}": older if stale else token,
                f"match:{match.pk}": match.version,
            },
        }
        response = host_client.post(
            team_events_url(world.tournament, "calendar_publish"),
            json.dumps(body),
            content_type="application/json",
        )
        assert response.status_code == (409 if stale else 400), stale
        match.refresh_from_db()
        assert match.visibility == "internal"
