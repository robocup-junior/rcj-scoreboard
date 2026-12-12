"""P-P4: events are published through the calendar's pop-up, like matches."""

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
from soccer.tests.factories import MatchFactory, StageFactory
from tests.calendar_tokens import with_tokens
from tests.helpers import make_caller, publish_items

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


def team_events_url(t, name, **kw):
    return reverse("tournament:" + name, kwargs={"slug": t.slug, **kw})


def test_cancelled_event_remains_publishable_but_not_draggable(host_client, world):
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
    assert item["edit"] is False
    assert item["publishable"] is True
    assert f"?plain=1&amp;items=event%3A{event.pk}" in html, re.findall(
        r".{0,70}plain=1.{0,100}", html
    )
    assert events_for_team(world.team, public=False)[0].status != "cancelled"
    preview = host_client.get(
        team_events_url(world.tournament, "calendar_publish_preview"),
        {"items": f"event:{event.pk}"},
    ).json()
    assert preview["items"][0]["changed"] is True


def test_plain_publish_is_scoped_and_postable(host_client, world):
    event = base.make(world, published=False)
    other = base.make(world, published=False)
    target = team_events_url(world.tournament, "team_event_publish")
    response = host_client.get(target, {"plain": "1", "items": f"event:{event.pk}"})
    assert response.status_code == 200
    assert event.name in response.content.decode()
    response = host_client.post(
        target + f"?plain=1&items=event:{event.pk}",
        {"ids": [event.pk], f"event_token_{event.pk}": event.updated_at.isoformat()},
    )
    assert response.status_code == 302
    event.refresh_from_db()
    other.refresh_from_db()
    assert event.publish_state == "published"
    assert other.publish_state == "draft"


def test_cancelled_status_does_not_claim_unpublished_state_is_seen(host_client, world):
    event = base.make(world, published=False)
    publish_events(world.tournament, [event])
    event = set_cancelled(world.tournament, event, cancelled=True)
    html = host_client.get(
        team_events_url(world.tournament, "team_event_edit", pk=event.pk)
    ).content.decode()
    assert "Teams see it as cancelled" not in html
    assert "Publish the change" in html
    assert events_for_team(world.team, public=False)[0].status != "cancelled"


def test_plain_publish_refuses_stale_event(host_client, world):
    event = base.make(world, published=False)
    target = (
        team_events_url(world.tournament, "team_event_publish") + f"?plain=1&items=event:{event.pk}"
    )
    before = event.updated_at.isoformat()
    assert host_client.get(target).status_code == 200
    event.name = "Changed since preview"
    event.save()
    response = host_client.post(target, {"ids": [event.pk], f"event_token_{event.pk}": before})
    event.refresh_from_db()
    assert response.status_code == 409
    assert event.publish_state == "draft"


def test_match_deep_link_fallback_publishes_only_that_match(host_client, world):
    from soccer.publish.snapshot import INTERNAL
    from soccer.tests.factories import MatchFactory, StageFactory

    stage = StageFactory(league=world.league)
    match = MatchFactory(stage=stage, home_team=world.team, visibility=INTERNAL)
    other = MatchFactory(stage=stage, home_team=world.team, visibility=INTERNAL)
    calendar = host_client.get(
        team_events_url(world.tournament, "calendar"), {"publish": f"match:{match.pk}"}
    )
    assert f"?plain=1&amp;items=match%3A{match.pk}" in calendar.content.decode()
    target = (
        team_events_url(world.tournament, "team_event_publish") + f"?plain=1&items=match:{match.pk}"
    )
    response = host_client.get(target)
    assert response.status_code == 200
    assert match.code in response.content.decode()
    response = host_client.post(
        target, {"match_ids": [match.pk], f"match_token_{match.pk}": match.version}
    )
    assert response.status_code == 302
    match.refresh_from_db()
    other.refresh_from_db()
    assert match.visibility != INTERNAL
    assert other.visibility == INTERNAL


def test_publishable_respects_editable_league_scope(world):
    from core.calendar.feed import FeedContext
    from core.roles import Cap
    from core.team_events.feed import TeamEventsFeed
    from core.tests.factories import LeagueFactory, TeamFactory

    other = LeagueFactory(tournament=world.tournament, league_type="soccer")
    other_team = TeamFactory(league=other)
    event = base.make(world, published=False)
    event.teams.set([other_team])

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
    result = next(row for row in TeamEventsFeed().items(ctx) if row["id"] == event.pk)
    assert result["edit"] is True
    assert result["publishable"] is False


def test_stale_match_refuses_the_whole_mixed_fallback(host_client, world):
    from soccer.tests.factories import MatchFactory, StageFactory

    event = base.make(world, published=False)
    match = MatchFactory(stage=StageFactory(league=world.league), visibility="internal")
    target = (
        team_events_url(world.tournament, "team_event_publish")
        + f"?plain=1&items=event:{event.pk},match:{match.pk}"
    )
    response = host_client.get(target)
    assert response.status_code == 200
    assert f'name="event_token_{event.pk}"' in response.content.decode()
    assert f'name="match_token_{match.pk}"' in response.content.decode()
    old_version = match.version
    match.version += 1
    match.save(update_fields=["version"])
    response = host_client.post(
        target,
        {
            "ids": [event.pk],
            "match_ids": [match.pk],
            f"event_token_{event.pk}": event.updated_at.isoformat(),
            f"match_token_{match.pk}": old_version,
        },
    )
    assert response.status_code == 409
    event.refresh_from_db()
    match.refresh_from_db()
    assert event.publish_state == "draft"
    assert match.visibility == "internal"


def test_plain_match_fallback_does_not_cross_tournament(client, world):
    from core.tests.factories import LeagueFactory
    from soccer.tests.factories import MatchFactory, StageFactory

    other = LeagueFactory()
    match = MatchFactory(stage=StageFactory(league=other), visibility="internal")
    client.force_login(make_caller("soccer.committee", world.tournament))
    target = (
        team_events_url(world.tournament, "team_event_publish") + f"?plain=1&items=match:{match.pk}"
    )
    response = client.get(target)
    assert match.code not in response.content.decode()
    response = client.post(
        target, {"match_ids": [match.pk], f"match_token_{match.pk}": match.version}
    )
    assert response.status_code == 409
    match.refresh_from_db()
    assert match.visibility == "internal"


def test_cached_publish_scope_keeps_people_only_distinct_from_everyone(world):
    from core.team_events.service import event_league_ids, scope_league_ids

    event = base.make(world, published=False)
    event.teams.clear()
    event.audience = {"people": {"referees": [123]}}
    event.save()
    leagues = [world.league]
    assert scope_league_ids(event, leagues) is None
    assert event_league_ids(event) == set()
    assert event_league_ids(event, leagues=leagues, team_league_ids=set()) == set()
    event.audience = {"everyone": True}
    assert event_league_ids(event) == {world.league.pk}
    assert event_league_ids(event, leagues=leagues, team_league_ids=set()) == {world.league.pk}


def test_cancelled_drafts_cannot_be_published_but_published_cancellations_can(host_client, world):
    from tests.helpers import publish_items

    draft = base.make(world, published=False)
    draft = set_cancelled(world.tournament, draft, cancelled=True)
    data = json.loads(
        re.search(
            r'<script id="cal-data" type="application/json">(.*?)</script>',
            host_client.get(team_events_url(world.tournament, "calendar")).content.decode(),
            re.S,
        )[1]
    )
    assert next(row for row in data["events"] if row["id"] == draft.pk)["publishable"] is False
    preview = host_client.get(
        team_events_url(world.tournament, "calendar_publish_preview"),
        {"items": f"event:{draft.pk}"},
    ).json()
    assert preview["items"] == []
    fallback = host_client.get(
        team_events_url(world.tournament, "team_event_publish"),
        {"plain": "1", "items": f"event:{draft.pk}"},
    )
    assert f'name="ids" value="{draft.pk}"' not in fallback.content.decode()
    assert publish_items(host_client, world.tournament, [("event", draft.pk)]).status_code == 400
    draft.refresh_from_db()
    assert draft.published_at is None

    live = base.make(world, published=False)
    publish_events(world.tournament, [live])
    live = set_cancelled(world.tournament, live, cancelled=True)
    assert host_client.get(
        team_events_url(world.tournament, "calendar_publish_preview"), {"items": f"event:{live.pk}"}
    ).json()["items"]
    assert publish_items(host_client, world.tournament, [("event", live.pk)]).status_code == 200
    live.refresh_from_db()
    assert live.published_snapshot["status"] == "cancelled"


def test_command_state_preserves_accurate_discard_after_cancel_and_reinstate(host_client, world):
    event = base.make(world, published=False)
    publish_events(world.tournament, [event])
    event.refresh_from_db()
    event.name = "Renamed before cancellation"
    event.save()
    for verb in ("team_event_cancel", "team_event_reinstate"):
        result = host_client.post(
            team_events_url(world.tournament, verb, pk=event.pk),
            json.dumps({"token": event.updated_at.isoformat()}),
            content_type="application/json",
        )
        assert result.status_code == 200
        html = result.json()["state"]["status_html"]
        assert "Discard the change" in html
        assert "renamed" in html
        if verb == "team_event_cancel":
            assert "cancelled" in html
        event.refresh_from_db()


def test_committee_cannot_publish_a_cancelled_draft(client, world):
    from tests.helpers import publish_items

    client.force_login(make_caller("soccer.committee", world.tournament))
    draft = set_cancelled(world.tournament, base.make(world, published=False), cancelled=True)
    assert publish_items(client, world.tournament, [("event", draft.pk)]).status_code == 400
    draft.refresh_from_db()
    assert draft.published_at is None


def test_publish_service_rejects_cancelled_draft_without_partial_batch(world):
    from core.team_events.service import TeamEventError

    valid = base.make(world, published=False)
    cancelled = set_cancelled(world.tournament, base.make(world, published=False), cancelled=True)
    with pytest.raises(TeamEventError, match="cancelled draft"):
        publish_events(world.tournament, [valid, cancelled])
    valid.refresh_from_db()
    assert valid.published_at is None


@pytest.mark.parametrize("stale", [True, False])
def test_cancelled_draft_in_mixed_publish_refuses_all_items(host_client, world, stale):
    from soccer.tests.factories import MatchFactory, StageFactory

    draft = base.make(world, published=False)
    match = MatchFactory(stage=StageFactory(league=world.league), visibility="internal")
    original_token = draft.updated_at.isoformat()
    draft = set_cancelled(world.tournament, draft, cancelled=True)
    token = original_token if stale else draft.updated_at.isoformat()
    body = {
        "verb": "publish",
        "items": [{"kind": "event", "id": draft.pk}, {"kind": "match", "id": match.pk}],
        "tokens": {f"event:{draft.pk}": token, f"match:{match.pk}": match.version},
    }
    response = host_client.post(
        team_events_url(world.tournament, "calendar_publish"),
        json.dumps(body),
        content_type="application/json",
    )
    assert response.status_code == (409 if stale else 400)
    match.refresh_from_db()
    draft.refresh_from_db()
    assert match.visibility == "internal"
    assert draft.published_at is None


def test_cancelled_marker_is_correct_on_page_and_command_updates(host_client, world):
    event = base.make(world, published=False)
    edit = team_events_url(world.tournament, "team_event_edit", pk=event.pk)
    html = host_client.get(edit).content.decode()
    assert "<span data-status-cancelled hidden>" in html
    for verb, marker in (
        ("team_event_cancel", "<span data-status-cancelled>"),
        ("team_event_reinstate", "<span data-status-cancelled hidden>"),
    ):
        response = host_client.post(
            team_events_url(world.tournament, verb, pk=event.pk),
            json.dumps({"token": event.updated_at.isoformat()}),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert marker in response.json()["state"]["status_html"]
        event.refresh_from_db()
        assert marker in host_client.get(edit).content.decode()
