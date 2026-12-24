"""Where a Line map's start and a map's league type come from (Shape 51): the first start-role tile
and the league's subleague on an unlocked map; a locked map keeps what it was judged with. Placing,
removing a start tile are cases of ``fixtures/line_placement.json``; moving one is in
``tests/browser/test_rescue_line_builder.py``."""

import json

import pytest
from django.urls import reverse

from rescue.maps.checks import check_line
from rescue.maps.line_placement import sync_start
from rescue.models import RescueLeagueConfig, RescueMap, RescueRun
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory, RescueRunFactory
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.maze_map_editor_helpers import maze_document
from rescue.tests.views_helpers import _map_editor_url, _run_stage

pytestmark = pytest.mark.django_db


def of_subleague(tournament, subleague):
    stage = _run_stage(tournament, stage_type=subleague.removesuffix("_entry"))
    RescueLeagueConfig.objects.update_or_create(
        league=stage.league, defaults={"subleague": subleague}
    )
    return stage


def save(client, stage, map_, document, **extra):
    url = _map_editor_url(stage.league.tournament, stage.league, stage, map_)
    post = {"action": "save", "name": map_.name, "live_victims": 0, "dead_victims": 0}
    response = client.post(url, {**post, **extra, "definition_json": json.dumps(document)})
    assert response.status_code == 302
    map_.refresh_from_db()
    return map_.definition


@pytest.mark.parametrize(
    ("subleague", "league_type"),
    [("line", "standard"), ("line_entry", "entry"), ("maze", "standard"), ("maze_entry", "entry")],
)
def test_a_saved_map_takes_its_leagues_type_whatever_was_posted(
    host_client, tournament, subleague, league_type
):
    stage = of_subleague(tournament, subleague)
    posted = "standard" if league_type == "entry" else "entry"
    if stage.stage_type == "line":
        map_ = RescueMapFactory(stage=stage, definition=line_doc(["begin h"]))
        document = line_doc(["begin h"], league_type=posted)
    else:
        map_ = RescueMazeMapFactory(stage=stage)
        document = maze_document(league_type=posted)
    saved = save(host_client, stage, map_, document, league_type=posted)
    assert saved["league_type"] == league_type


def test_an_unlocked_map_opens_and_saves_without_a_start_set_by_hand(host_client, tournament):
    stage = of_subleague(tournament, "line_entry")
    doc = line_doc(["h* h"])
    map_ = RescueMapFactory(stage=stage, definition=doc)
    url = _map_editor_url(tournament, stage.league, stage, map_)
    page = host_client.get(url).context
    shown = page["map_document"]
    assert (shown["start"], shown["league_type"]) == (None, "entry")
    assert page["builder_environment"]["unsaved"] is True
    assert "no-start" in {p.code for p in check_line(shown, None, None)}
    assert save(host_client, stage, map_, doc)["start"] is None
    again = host_client.get(url).context["builder_environment"]
    assert again["unsaved"] is False and again["savedAt"]


def test_a_locked_map_keeps_its_start_and_type_and_the_checks_name_the_start(
    host_client, tournament
):
    stage = of_subleague(tournament, "line_entry")
    map_ = RescueMapFactory(stage=stage, definition=line_doc(["h* h"]))
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    url = _map_editor_url(tournament, stage.league, stage, map_)
    page = host_client.get(url).context
    shown = page["map_document"]
    assert shown["start"] == {"x": 0, "y": 0, "z": 0}
    assert shown["league_type"] == "standard"
    assert page["builder_environment"]["unsaved"] is False
    found = {p.code: p for p in check_line(shown, None, None)}
    assert found["start-by-hand"].tiles == ("0,0,0",)
    # its copy is unlocked, so it takes the league's type and drops the start set by hand
    assert host_client.post(url, {"action": "duplicate"}).status_code == 302
    copy_ = RescueMap.objects.exclude(pk=map_.pk).get(stage=stage).definition
    assert (copy_["start"], copy_["league_type"]) == (None, "entry")


def test_a_map_not_saved_since_cannot_be_marked_ready_with_its_start_set_by_hand(
    host_client, tournament
):
    stage = of_subleague(tournament, "line")
    map_ = RescueMapFactory(stage=stage, definition=line_doc(["h* h"]))
    ready = reverse(
        "rescue:stage_map_ready", args=[tournament.slug, stage.league.abbrev, stage.pk, map_.pk]
    )
    response = host_client.post(ready, {"action": "ready"}, follow=True)
    assert "save it first" in response.content.decode()
    map_.refresh_from_db()
    assert not map_.is_finished


def test_two_start_tiles_are_a_must_fix_and_the_route_starts_at_the_first():
    doc = line_doc(["begin h begin"])
    doc["start"] = None
    sync_start(doc)
    assert doc["start"] == {"x": 0, "y": 0, "z": 0}
    many = next(p for p in check_line(doc, None, None) if p.code == "many-starts")
    assert (many.level, many.tiles) == ("must", ("0,0,0", "2,0,0"))


def test_the_public_builder_keeps_the_choice_of_league_type(client):
    page = client.get(reverse("rescue_public:line"))
    assert "league_type" in page.context["form"].fields
