"""D-V4-14: the final ranking and the awards are published by hand."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.scopes import StaffSnapshot
from core.setup.todo import stage_step
from core.tests.factories import StageEntryFactory, TeamFactory, UserFactory
from soccer.models import Match
from soccer.tests.overall_results_helpers import _finished_stage, _items, _urls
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
    response = client.post(publish, {"action": "publish", "next": "//evil.example/"})
    assert response["Location"].startswith("/t/")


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


def facet_the_stage_row_link_stops_saying_publish_once_the_ranking_is_published(
    public_tournament, league
):
    """The league page's stage row keeps its link to the standings, named for what is left."""
    stage = _finished_stage(public_tournament, league)
    staff = StaffSnapshot(everything=True)
    assert stage_step(_items(league).values(), stage, staff).title == "Publish the final ranking"
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    link = stage_step(_items(league).values(), stage, staff)
    assert (link.title, link.url) == ("Final ranking", _urls(stage)[0])


def facet_unpublish_says_knockout_rankings_stay_hidden(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    client.force_login(host)
    client.post(publish, {"action": "publish"})
    response = client.post(publish, {"action": "unpublish"})
    texts = " ".join(str(m) for m in get_messages(response.wsgi_request))
    assert "knockout rankings stay hidden" in texts
    assert "the public sees the live standings only" not in texts


def facet_publish_says_who_sees_the_ranking(client, public_tournament, league, host):
    """#944: "everyone who can see this tournament", and a private tournament is named."""
    stage = _finished_stage(public_tournament, league)
    _page, publish = _urls(stage)
    client.force_login(host)
    texts = {}
    for is_public in (True, False):
        public_tournament.is_public = is_public
        public_tournament.save(update_fields=["is_public"])
        client.post(publish, {"action": "unpublish"})
        response = client.post(publish, {"action": "publish"})
        texts[is_public] = [str(m) for m in get_messages(response.wsgi_request)][-1]
    assert "now public" not in texts[True] + texts[False]
    assert "still private" in texts[False] and "still private" not in texts[True]


def facet_publish_next_round_todo_is_there_even_without_times(public_tournament, league):
    """D-W-34: the next round with internal matches, whatever is still unknown."""
    from core.tests.factories import StageFactory
    from soccer.models import STAGE_TYPE_SWISS
    from soccer.tests.factories import SoccerStageConfigFactory

    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS, name="Swiss")
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    a, b = (TeamFactory(league=league) for _ in range(2))
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)
    from soccer.fixtures import generate_swiss_round

    generate_swiss_round(stage)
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
        facet_only_schedule_editors_may_publish_the_final_ranking,
        facet_next_url_must_be_local,
        facet_todo_items_remind_to_publish_the_final_ranking_only,
        facet_the_stage_row_link_stops_saying_publish_once_the_ranking_is_published,
        facet_unpublish_says_knockout_rankings_stay_hidden,
        facet_publish_says_who_sees_the_ranking,
        facet_publish_next_round_todo_is_there_even_without_times,
    )
