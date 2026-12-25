"""D-V4-14: the final ranking and the awards are published by hand."""

import pytest
from django.utils import timezone

from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
)
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.overall_results_helpers import _finished_stage, _items, _urls
from soccer.tests.standings_views_helpers import completed
from tests.facets import scenario
from tests.helpers import change, make_caller, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def host(client, public_tournament):
    return make_caller("host", public_tournament)


def facet_final_ranking_is_internal_until_a_host_publishes(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    page, publish = _urls(stage)
    full = url("soccer:league_standings", league)
    assert "Final ranking" not in client.get(full).content.decode()

    client.force_login(host)
    html = client.get(page).content.decode()
    assert "Final ranking internal" in html and "Publish final ranking" in html
    assert client.post(publish, {"action": "publish", "next": page}).status_code == 302
    league.refresh_from_db()
    assert league.final_ranking_published_at is not None

    client.logout()
    html = client.get(full).content.decode()
    assert "Final ranking" in html and "Publish final ranking" not in html

    client.force_login(host)
    client.post(publish, {"action": "unpublish"})
    league.refresh_from_db()
    assert league.final_ranking_published_at is None
    client.logout()
    assert "Final ranking" not in client.get(full).content.decode()


def facet_no_final_ranking_between_swiss_rounds(host_client, public_tournament, league):
    """A3: every match of round 1 is reported, but the stage plays three rounds."""
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    config = SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    teams = [StageEntryFactory(stage=stage).team for _ in range(2)]
    completed(stage, *teams, 1, 0, stage_round=StageRoundFactory(stage=stage, index=1))
    page, publish = _urls(stage)
    card = host_client.get(page).context["card"]
    assert (card["final_ready"], card["is_final_table"]) == (False, False)
    host_client.post(publish, {"action": "publish"})
    league.refresh_from_db()
    assert league.final_ranking_published_at is None
    # The host ends the stage after round 1: now it is the final table.
    change(config, swiss_rounds=1)
    assert host_client.get(page).context["card"]["final_ready"]
    host_client.post(publish, {"action": "publish"})
    league.refresh_from_db()
    assert league.final_ranking_published_at is not None


def facet_only_schedule_editors_may_publish_the_final_ranking(client, public_tournament, league):
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    assert client.post(publish, {"action": "publish"}).status_code in (302, 403, 404)
    league.refresh_from_db()
    assert league.final_ranking_published_at is None


def facet_next_url_must_be_local(host_client, public_tournament, league):
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    for unsafe in ("//evil.example/", "/\\evil.example"):
        response = host_client.post(publish, {"action": "publish", "next": unsafe})
        assert response["Location"].startswith("/t/"), unsafe


def facet_todo_items_remind_to_publish_the_final_ranking_only(public_tournament, league):
    stage = _finished_stage(public_tournament, league)
    steps = _items(league)
    assert steps["publish_final_ranking"].done is False
    assert steps["publish_final_ranking"].ready is True
    assert "publish_awards" not in steps  # the awards are staff only: nothing to publish
    change(league, final_ranking_published_at=timezone.now())
    assert _items(league)["publish_final_ranking"].done
    assert stage.league_id == league.pk


def facet_publish_next_round_todo_is_there_even_without_times(public_tournament, league):
    """D-W-34: the next round with internal matches, whatever is still unknown."""
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS, name="Swiss")
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    a, b = (TeamFactory(league=league) for _ in range(2))
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)
    from soccer.fixtures.generate import generate_fixtures

    generate_fixtures(stage)
    item = _items(league)["publish_next_round"]
    assert item.done is False and item.title == "Publish the next round (Round 1)"
    assert "to be scheduled" in item.hint
    from soccer.publish.matches import publish_quietly

    publish_quietly(Match.objects.filter(stage=stage))
    item = _items(league)["publish_next_round"]
    assert item.done is True


test_the_overall_results = scenario("league", "host")
