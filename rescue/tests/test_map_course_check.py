"""The on-field check of a map (D95): ticks saved on the server, Mark ready, and any edit going back to Draft."""

import io
import json

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.maps import course_check
from rescue.models import RescueMap
from rescue.tests.factories import RescueMazeMapFactory
from rescue.tests.maze_map_editor_helpers import _document_post_data, _maze_stage, maze_document
from rescue.tests.views_helpers import _map_editor_url, _map_import_url, _member
from tests.world import module_world

pytestmark = pytest.mark.django_db

TILES = ["0,0,0", "1,0,0", "2,0,0"]


def build_world():
    """A Maze stage and a host of its tournament."""
    tournament = TournamentFactory(is_public=False)
    return _maze_stage(tournament), _member(tournament, TournamentMembership.Role.HOST)


world = module_world(build_world)


@pytest.fixture
def course(client, world):
    stage, host = world
    client.force_login(host)
    return RescueMazeMapFactory(stage=stage, definition=maze_document(finished=False))


def url(name, course):
    stage = course.stage
    return reverse(
        f"rescue:{name}",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": course.pk,
        },
    )


def tick(client, course, tiles, ticked=True):
    return client.post(
        url("stage_map_check_tick", course),
        json.dumps({"tiles": tiles, "ticked": ticked}),
        content_type="application/json",
    )


def mark(client, course, action="ready"):
    client.post(url("stage_map_ready", course), {"action": action})
    course.refresh_from_db()
    return course.is_finished


@pytest.mark.sweep
def test_ticks_are_kept_per_map_with_who_and_when(client, course):
    other = RescueMazeMapFactory(stage=course.stage, definition=maze_document())
    assert tick(client, course, TILES[:2]).status_code == 200
    assert tick(client, course, TILES[1:]).json()["ticks"].keys() == set(TILES)
    ticks = client.get(url("stage_map_check_tick", course)).json()["ticks"]
    assert set(ticks) == set(TILES)
    assert ticks["1,0,0"] == course.__class__.objects.get(pk=course.pk).course_check["1,0,0"]
    assert ticks["0,0,0"]["by"]["id"] and ticks["0,0,0"]["at"]
    assert not RescueMap.objects.get(pk=other.pk).course_check
    tick(client, course, ["1,0,0"], ticked=False)
    assert set(client.get(url("stage_map_check_tick", course)).json()["ticks"]) == {
        "0,0,0",
        "2,0,0",
    }


def test_a_tile_ticked_twice_keeps_its_first_tick_and_a_stranger_tile_is_refused(client, course):
    tick(client, course, ["0,0,0"])
    first = RescueMap.objects.get(pk=course.pk).course_check["0,0,0"]
    tick(client, course, ["0,0,0"])
    assert RescueMap.objects.get(pk=course.pk).course_check["0,0,0"] == first
    assert tick(client, course, ["9,9,9"]).status_code == 400


@pytest.mark.sweep
def test_maze_check_covers_every_square_but_the_holes():
    document = maze_document(size=(3, 2, 1), holes=[[1, 1]])
    assert course_check.tiles(document) == ["0,0,0", "1,0,0", "2,0,0", "0,1,0", "2,1,0"]


def test_mark_ready_needs_every_tile_ticked_and_no_must_fix(client, course):
    tick(client, course, TILES[:2])
    assert mark(client, course) is False
    tick(client, course, TILES[2:])
    assert mark(client, course) is True
    assert set(course.course_check) == set(TILES)  # marking ready leaves the ticks
    assert mark(client, course, "draft") is False
    assert set(course.course_check) == set(TILES)  # and so does going back to Draft


def test_mark_ready_is_refused_while_the_checks_have_a_must_fix(client, course):
    course.definition = maze_document(start=None)  # no start tile: a Must fix
    course.save()
    tick(client, course, TILES)
    assert mark(client, course) is False


def post_document(client, course, document):
    return client.post(
        _map_editor_url(course.stage.league.tournament, course.stage.league, course.stage, course),
        _document_post_data(document),
    )


@pytest.mark.sweep
def test_an_edit_makes_the_map_a_draft_again_and_clears_the_ticks(client, course):
    tick(client, course, TILES)
    assert mark(client, course) is True
    changed = maze_document(walls=[(1, 0, 0, "west")])
    assert post_document(client, course, changed).status_code in (302, 303)
    course.refresh_from_db()
    assert (course.is_finished, course.course_check) == (False, {})
    assert course.definition["walls"]


def test_a_save_that_changes_nothing_keeps_the_check(client, course):
    tick(client, course, TILES)
    assert mark(client, course) is True
    assert post_document(client, course, course.definition).status_code in (302, 303)
    course.refresh_from_db()
    assert course.is_finished and course.course_check


@pytest.mark.sweep
def test_importing_a_file_makes_a_draft_even_when_it_says_finished(client, course):
    tick(client, course, TILES)
    assert mark(client, course) is True
    upload = io.BytesIO(
        json.dumps({**maze_document(walls=[(1, 0, 0, "west")]), "finished": True}).encode()
    )
    upload.name = "map.json"
    stage = course.stage
    client.post(
        _map_import_url(stage.league.tournament, stage.league, stage, course), {"file": upload}
    )
    course.refresh_from_db()
    assert (course.is_finished, course.course_check, course.definition["finished"]) == (
        False,
        {},
        False,
    )


def test_a_duplicate_is_a_draft_with_no_ticks(client, course):
    tick(client, course, TILES)
    mark(client, course)
    stage = course.stage
    client.post(
        _map_editor_url(stage.league.tournament, stage.league, stage, course),
        _document_post_data(course.definition, action="duplicate"),
    )
    copy = RescueMap.objects.exclude(pk=course.pk).get(stage=stage)
    assert (copy.is_finished, copy.course_check) == (False, {})
