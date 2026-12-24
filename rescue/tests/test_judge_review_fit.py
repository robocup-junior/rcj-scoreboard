"""The Review page's scoring zone aims at one screen (D134, D144): what the list holds depends on the stage's
maps, so the designer measures the Review arrangement against each map."""

import pytest

from rescue.judge import review_fit, screen
from rescue.tests.factories import RescueMapFactory
from rescue.tests.judge_designer_helpers import opened, post_json, save_body, tile
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("loop_screens")]


def _review_checks(client, stage, **land_list):
    body = save_body(opened(client, stage))
    tile(body, "f:rv_list", page="review").update(land_list)
    preview = post_json(client, stage, {**body, "action": "preview"}).json()
    return body, [c for c in preview["checks"] if c["sel"].startswith("tile:f:rv_list")]


def test_a_review_list_too_short_for_a_map_is_a_note_that_names_the_map_and_does_not_block_save(
    client,
):
    stage = _run_stage()
    RescueMapFactory(stage=stage, name="CMS Final", definition=_map_with_two_checkpoints())

    _, found = _review_checks(client, stage)
    assert found == []  # the bundled arrangement holds a 3-stretch map

    body, found = _review_checks(client, stage, w=328, h=312)  # the least a list tile may be
    assert [c["level"] for c in found] == ["note"]
    assert "Map “CMS Final” (3 stretches) has more than fits one screen" in found[0]["text"]
    assert "shown smaller" in found[0]["text"]
    assert post_json(client, stage, body).status_code == 200  # one screen is a goal, not a rule


def test_a_stored_review_arrangement_from_before_the_zone_is_repaired_when_read():
    from rescue.judge import layouts

    old = {
        "review": {
            "land": [
                {"ref": "f:rv_list", "x": 0, "y": 0, "w": 600, "h": 700},
                {"ref": "f:rv_score", "x": 608, "y": 0, "w": 408, "h": 384},
                {"ref": "f:rv_sign", "x": 608, "y": 392, "w": 408, "h": 300},
                {"ref": "b:note", "x": 0, "y": 392, "w": 328, "h": 56},
            ],
            "port": [
                {"ref": "f:rv_score", "x": 0, "y": 0, "w": 760, "h": 384},
                {"ref": "f:rv_list", "x": 0, "y": 392, "w": 760, "h": 456},
                {"ref": "f:rv_sign", "x": 0, "y": 856, "w": 760, "h": 280},
            ],
        }
    }
    fixed = layouts.repair_review(old)["review"]
    land = {t["ref"]: t for t in fixed["land"]}
    assert "f:rv_sign" not in land and "f:rv_sign" not in {t["ref"] for t in fixed["port"]}
    assert {t["ref"] for t in fixed["port"]} == {"f:rv_score", "f:rv_list"}
    assert land["f:rv_list"]["h"] == 568  # reached below the zone: the default arrangement
    assert land["f:rv_score"]["h"] == 568 and "b:note" not in land  # the defaults fill the zone
    assert {t["ref"]: t["h"] for t in fixed["port"]} == {"f:rv_score": 248, "f:rv_list": 632}


@pytest.mark.parametrize(
    ("facts", "routes", "said"),
    [
        ({"name": "Solo", "stretches": 1, "map_rows": 20}, True, "Map “Solo” (1 stretch) has"),
        ({"name": "Maze 3", "stretches": 0, "map_rows": 40}, False, "Map “Maze 3” has"),
        ({"name": None, "stretches": 4, "map_rows": 40}, False, "The sample map has"),
        (
            {"name": None, "stretches": 4, "map_rows": 40},
            True,
            "The sample route (4 stretches) has",
        ),
    ],
)
def test_a_finding_counts_stretches_only_where_the_rules_have_them_and_says_one_stretch(
    client, facts, routes, said
):
    stage = _run_stage()
    layout = opened(client, stage)["bundle"]["screen"]
    targets = screen.targets_for(stage)
    if not routes:
        targets.rounds = lambda: {}
    found = review_fit.checks(layout, targets, [{**facts, "map_rows": 400}])
    assert any(said in c["text"] for c in found)
