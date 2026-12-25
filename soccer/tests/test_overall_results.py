"""D-V4-14: the final ranking and the awards are published by hand."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.overall_results_helpers import _finished_stage, _items, _urls
from soccer.tests.standings_views_helpers import completed
from tests.facets import run_facets

pytestmark = pytest.mark.django_db


@pytest.fixture
def host(client, public_tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=public_tournament, role="host")
    return user


def facet_final_ranking_is_internal_until_a_host_publishes(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    page, publish = _urls(stage)
    full = reverse(
        "soccer:league_standings", kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev}
    )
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


def facet_no_final_ranking_between_swiss_rounds(client, public_tournament, league, host):
    """A3: every match of round 1 is reported, but the stage plays three rounds."""
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    config = SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    teams = [StageEntryFactory(stage=stage).team for _ in range(2)]
    completed(stage, *teams, 1, 0, stage_round=StageRoundFactory(stage=stage, index=1))
    page, publish = _urls(stage)
    client.force_login(host)
    card = client.get(page).context["card"]
    assert (card["final_ready"], card["is_final_table"]) == (False, False)
    client.post(publish, {"action": "publish"})
    league.refresh_from_db()
    assert league.final_ranking_published_at is None
    # The host ends the stage after round 1: now it is the final table.
    config.swiss_rounds = 1
    config.save()
    assert client.get(page).context["card"]["final_ready"]
    client.post(publish, {"action": "publish"})
    league.refresh_from_db()
    assert league.final_ranking_published_at is not None


def facet_only_schedule_editors_may_publish_the_final_ranking(client, public_tournament, league):
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    assert client.post(publish, {"action": "publish"}).status_code in (302, 403, 404)
    league.refresh_from_db()
    assert league.final_ranking_published_at is None


def facet_next_url_must_be_local(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    client.force_login(host)
    for unsafe in ("//evil.example/", "/\\evil.example"):
        response = client.post(publish, {"action": "publish", "next": unsafe})
        assert response["Location"].startswith("/t/"), unsafe


def facet_todo_items_remind_to_publish_the_final_ranking_only(public_tournament, league):
    stage = _finished_stage(public_tournament, league)
    steps = _items(league)
    assert steps["publish_final_ranking"].done is False
    assert steps["publish_final_ranking"].ready is True
    assert "publish_awards" not in steps  # the awards are staff only: nothing to publish
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    assert _items(league)["publish_final_ranking"].done
    assert stage.league_id == league.pk


def facet_unpublish_says_knockout_rankings_stay_hidden(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    client.force_login(host)
    client.post(publish, {"action": "publish"})
    response = client.post(publish, {"action": "unpublish"})
    texts = " ".join(str(m) for m in get_messages(response.wsgi_request))
    assert "knockout rankings stay hidden" in texts
    assert "the public sees the live standings only" not in texts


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


def test_the_overall_results(client, public_tournament, league, host):
    """The final ranking's publication: one league per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_final_ranking_is_internal_until_a_host_publishes,
        facet_no_final_ranking_between_swiss_rounds,
        facet_only_schedule_editors_may_publish_the_final_ranking,
        facet_next_url_must_be_local,
        facet_todo_items_remind_to_publish_the_final_ranking_only,
        facet_unpublish_says_knockout_rankings_stay_hidden,
        facet_publish_next_round_todo_is_there_even_without_times,
    )
