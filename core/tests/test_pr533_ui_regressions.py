"""Calendar cancellation and no-JS publishing regressions."""

import json
import re

import pytest
from django.urls import reverse

from core.team_events import events_for_team, publish_events, set_cancelled
from core.tests import test_team_events_notify as base
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db
world = base.world


@pytest.fixture
def host_client(client, world):
    client.force_login(make_caller("host", world.tournament))
    return client


def url(t, name, **kw):
    return reverse("tournament:" + name, kwargs={"slug": t.slug, **kw})


def test_cancelled_event_remains_publishable_but_not_draggable(host_client, world):
    event = base.make(world, published=False)
    publish_events(world.tournament, [event])
    event = set_cancelled(world.tournament, event, cancelled=True)
    html = host_client.get(
        url(world.tournament, "calendar"), {"publish": f"event:{event.pk}"}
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
        url(world.tournament, "calendar_publish_preview"), {"items": f"event:{event.pk}"}
    ).json()
    assert preview["items"][0]["changed"] is True


def test_plain_publish_is_scoped_and_postable(host_client, world):
    event = base.make(world, published=False)
    other = base.make(world, published=False)
    target = url(world.tournament, "team_event_publish")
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
    html = host_client.get(url(world.tournament, "team_event_edit", pk=event.pk)).content.decode()
    assert "Teams see it as cancelled" not in html
    assert "Publish the change" in html
    assert events_for_team(world.team, public=False)[0].status != "cancelled"


def test_publish_popup_submits_the_previewed_selection_and_action():
    import shutil
    import subprocess
    from pathlib import Path

    if shutil.which("node") is None:
        pytest.skip("Node is not installed")
    subprocess.run(
        ["node", str(Path(__file__).parent / "js/calendar_publish_snapshot.cjs")], check=True
    )


def test_plain_publish_refuses_stale_event(host_client, world):
    event = base.make(world, published=False)
    target = url(world.tournament, "team_event_publish") + f"?plain=1&items=event:{event.pk}"
    before = event.updated_at.isoformat()
    assert host_client.get(target).status_code == 200
    event.name = "Changed since preview"
    event.save()
    response = host_client.post(target, {"ids": [event.pk], f"event_token_{event.pk}": before})
    event.refresh_from_db()
    assert response.status_code == 409
    assert event.publish_state == "draft"


def test_match_deep_link_fallback_publishes_only_that_match(host_client, world):
    from soccer.published import INTERNAL
    from soccer.tests.factories import MatchFactory, StageFactory

    stage = StageFactory(league=world.league)
    match = MatchFactory(stage=stage, home_team=world.team, visibility=INTERNAL)
    other = MatchFactory(stage=stage, home_team=world.team, visibility=INTERNAL)
    calendar = host_client.get(url(world.tournament, "calendar"), {"publish": f"match:{match.pk}"})
    assert f"?plain=1&amp;items=match%3A{match.pk}" in calendar.content.decode()
    target = url(world.tournament, "team_event_publish") + f"?plain=1&items=match:{match.pk}"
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
    from core.calendar_page import CalendarData
    from core.roles import Cap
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

    data = CalendarData(world.tournament, Staff())
    data.all_leagues = [world.league, other]
    data.visible = data.all_leagues
    data.visible_ids = {world.league.pk, other.pk}
    data._fields_raw = []
    result = next(row for row in data.events() if row["id"] == event.pk)
    assert result["edit"] is True
    assert result["publishable"] is False


def test_stale_match_refuses_the_whole_mixed_fallback(host_client, world):
    from soccer.tests.factories import MatchFactory, StageFactory

    event = base.make(world, published=False)
    match = MatchFactory(stage=StageFactory(league=world.league), visibility="internal")
    target = (
        url(world.tournament, "team_event_publish")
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
    target = url(world.tournament, "team_event_publish") + f"?plain=1&items=match:{match.pk}"
    response = client.get(target)
    assert match.code not in response.content.decode()
    response = client.post(
        target, {"match_ids": [match.pk], f"match_token_{match.pk}": match.version}
    )
    assert response.status_code == 409
    match.refresh_from_db()
    assert match.visibility == "internal"


def test_calendar_publish_scope_uses_prefetched_rows_without_per_event_queries(world):
    from unittest.mock import patch

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.calendar_page import CalendarData
    from core.roles import Cap
    from core.team_events import event_league_ids

    for _ in range(4):
        base.make(world, published=False)

    class Staff:
        def caps(self, league=None):
            return {Cap.SCHEDULE_VIEW, Cap.SCHEDULE_EDIT} if league else set()

    data = CalendarData(world.tournament, Staff())
    data.all_leagues = [world.league]
    data.visible = data.all_leagues
    data.visible_ids = {world.league.pk}
    data._fields_raw = []
    calls = []

    def measured(*args, **kwargs):
        with CaptureQueriesContext(connection) as queries:
            result = event_league_ids(*args, **kwargs)
        calls.append(len(queries))
        return result

    with patch("core.calendar_page.event_league_ids", side_effect=measured):
        result = data.events()
    assert len(result) == 4
    assert len(calls) == 4
    assert calls == [0, 0, 0, 0]


def test_cached_publish_scope_keeps_people_only_distinct_from_everyone(world):
    from core.team_events import event_league_ids, scope_league_ids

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
            host_client.get(url(world.tournament, "calendar")).content.decode(),
            re.S,
        )[1]
    )
    assert next(row for row in data["events"] if row["id"] == draft.pk)["publishable"] is False
    preview = host_client.get(
        url(world.tournament, "calendar_publish_preview"), {"items": f"event:{draft.pk}"}
    ).json()
    assert preview["items"] == []
    fallback = host_client.get(
        url(world.tournament, "team_event_publish"), {"plain": "1", "items": f"event:{draft.pk}"}
    )
    assert f'name="ids" value="{draft.pk}"' not in fallback.content.decode()
    assert publish_items(host_client, world.tournament, [("event", draft.pk)]).status_code == 400
    draft.refresh_from_db()
    assert draft.published_at is None

    live = base.make(world, published=False)
    publish_events(world.tournament, [live])
    live = set_cancelled(world.tournament, live, cancelled=True)
    assert host_client.get(
        url(world.tournament, "calendar_publish_preview"), {"items": f"event:{live.pk}"}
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
            url(world.tournament, verb, pk=event.pk),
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


def test_item_controller_applies_server_status_after_each_command():
    import shutil
    import subprocess
    from pathlib import Path

    if shutil.which("node") is None:
        pytest.skip("Node is not installed")
    subprocess.run(["node", str(Path(__file__).parent / "js/calendar_item_status.cjs")], check=True)


def test_committee_cannot_publish_a_cancelled_draft(client, world):
    from tests.helpers import publish_items

    client.force_login(make_caller("soccer.committee", world.tournament))
    draft = set_cancelled(world.tournament, base.make(world, published=False), cancelled=True)
    assert publish_items(client, world.tournament, [("event", draft.pk)]).status_code == 400
    draft.refresh_from_db()
    assert draft.published_at is None


def test_publish_service_rejects_cancelled_draft_without_partial_batch(world):
    from core.team_events import TeamEventError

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
        url(world.tournament, "calendar_publish"), json.dumps(body), content_type="application/json"
    )
    assert response.status_code == (409 if stale else 400)
    match.refresh_from_db()
    draft.refresh_from_db()
    assert match.visibility == "internal"
    assert draft.published_at is None


def test_cancelled_marker_is_correct_on_page_and_command_updates(host_client, world):
    event = base.make(world, published=False)
    edit = url(world.tournament, "team_event_edit", pk=event.pk)
    html = host_client.get(edit).content.decode()
    assert "<span data-status-cancelled hidden>" in html
    for verb, marker in (
        ("team_event_cancel", "<span data-status-cancelled>"),
        ("team_event_reinstate", "<span data-status-cancelled hidden>"),
    ):
        response = host_client.post(
            url(world.tournament, verb, pk=event.pk),
            json.dumps({"token": event.updated_at.isoformat()}),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert marker in response.json()["state"]["status_html"]
        event.refresh_from_db()
        assert marker in host_client.get(edit).content.decode()
