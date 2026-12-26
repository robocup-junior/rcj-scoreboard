"""P-C20 (step-3 slice): the audience shape, resolve, describe, tree, and the event mirror."""

import pytest

from core import audience as aud
from core.tests.audience_helpers import build_world
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_world)


@pytest.fixture
def tournament(world):
    return world["tournament"]


def test_the_live_list_and_the_tree_carry_counts(tournament, world):
    r = aud.resolve(tournament, {**aud.empty(), "disciplines": ["soccer"]})
    assert r.lines[0].startswith("3 teams (1 member, 2 mentors)") and "2 referees" in r.lines[1]
    tree = aud.tree(tournament)
    assert (
        tree[0]["id"] == "everyone"
        and tree[-1]["id"] == "volunteers:general"
        and tree[-1]["count"] == 1
    )
    soccer = next(n for n in tree if n["id"] == "discipline:soccer")
    assert [c["id"] for c in soccer["children"]] == [
        "teams:soccer",
        "referees:soccer",
        "volunteers:soccer",
    ]
    assert [c["count"] for c in soccer["children"][0]["children"]] == [2, 1]
    assert [c["count"] for c in soccer["children"][1]["children"]] == [1, 2]
    rescue = next(n for n in tree if n["id"] == "discipline:rescue")
    assert [c["id"] for c in rescue["children"]] == [
        "teams:rescue",
        "volunteers:rescue",
    ]  # no Rescue referees


def test_from_scope_is_the_audience_of_todays_fields(tournament, world):
    assert aud.from_scope()["everyone"] is True
    got = aud.from_scope(
        disciplines=["rescue"],
        leagues=[world["se"]],
        teams=[world["teams"]["sl"][0]],
        referees=[world["anna"]],
        users=[world["grant"].user],
    )
    assert got["everyone"] is False and got["disciplines"] == ["rescue"]
    assert got["sections"][0] == {
        "kind": "teams",
        "discipline": "soccer",
        "all": False,
        "leagues": [world["se"].pk],
        "teams": [world["teams"]["sl"][0].pk],
        "contacts": ["member", "mentor"],
    }
    assert got["sections"][1]["kind"] == "referees" and got["people"] == [world["grant"].user_id]
