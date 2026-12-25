"""The element type schema (``rescue/elements/schema.py``) and the seed types."""

import pytest

from rescue.elements.schema import (
    BUILTIN_TYPES,
    EFFECT_SCOPE,
    EFFECTS,
    PLACEMENTS,
    ROLE_SCOPE,
    ROLES,
    ElementTypeError,
    content_hash,
    effects_for,
    roles_for,
    validate_type,
)
from rescue.elements.seeds import seed_types

BASE = {"id": "cone", "name": "Cone", "placement": "corner"}
MAZE_BLOCK = {**BASE, "league": "maze", "placement": "fill", "effects": {"no_entry": True}}


@pytest.mark.sweep
def test_a_type_is_canonical_and_validating_it_again_changes_nothing():
    t = validate_type({**MAZE_BLOCK, "colour": "#ABCDEF"})
    assert t["colour"] == "#abcdef" and t["link"] is None and t["fields"] == []
    assert t["effects"] == {
        "no_entry": True,
        "ends_stretch": False,
        "zone_entrance": False,
        "zone_exit": False,
    }
    assert validate_type(t) == t


def test_unknown_effects_field_kinds_and_their_keys_are_kept():
    t = validate_type(
        {
            **BASE,
            "effects": {"glows": True},
            "fields": [{"key": "mood", "kind": "slider", "label": "Mood", "step": 5}],
        }
    )
    assert t["effects"]["glows"] is True
    assert t["fields"][0]["kind"] == "slider" and t["fields"][0]["step"] == 5


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"placement": "floating"}, "placement must be one of icon, fill, wall, corner"),
        ({"id": "no way"}, "needs an id that is a plain word"),
        ({"name": ""}, "name must be text"),
        ({"colour": "red"}, "colour must look like"),
        ({"league": "soccer"}, "league must be line or maze"),
        ({"link": {"values": {}}}, "a link needs the id of a rule set input"),
        ({"link": {"input": "i", "values": {"k": {"a": 1}}}}, "values a link fixes"),
        ({"effects": {"no_entry": "yes"}}, "effects are yes or no by name"),
        ({"name": "a\x00b"}, "name has a character that can't be stored"),
        ({"link": {"input": "i", "values": {"\ud800": 1}}}, "values a link fixes"),
        ({"effects": {"\ud800": True}}, "effects are yes or no by name"),
        ({"fields": [{"key": "a", "kind": "\x00"}]}, "needs a kind"),
        ({"fields": [{"key": "a", "kind": "choice", "options": ["\ud800"]}]}, "list of options"),
        (
            {"icon": {"kind": "svg", "value": "<svg><script>x()</script></svg>"}},
            "not an SVG drawing",
        ),
        ({"icon": {"kind": "png", "value": "x"}}, "base64"),
        ({"fields": [{"key": "a", "kind": "choice"}]}, "a choice needs a short list of options"),
        ({"fields": [{"key": "a", "kind": "rings"}]}, "rings need colours and states"),
        (  # Infinity is no number to count with: a plain refusal, not an OverflowError
            {
                "league": "maze",
                "fields": [
                    {
                        "key": "a",
                        "kind": "rings",
                        "rings": {"colours": {"K": float("inf")}, "states": {"s": 0}},
                    }
                ],
            },
            "must be a number",
        ),
        (
            {"fields": [{"key": "a", "kind": "tick"}, {"key": "a", "kind": "text"}]},
            "two fields have the same key",
        ),
    ],
)
def test_a_type_that_breaks_the_schema_is_refused_with_a_sentence(change, problem):
    with pytest.raises(ElementTypeError, match=problem):
        validate_type({**BASE, **change})


@pytest.mark.sweep
def test_the_hash_ignores_where_a_type_came_from_but_not_what_it_does():
    a = validate_type({**BASE, "source": "library:cone"})
    b = validate_type({**BASE, "source": "tournament:3", "hash": "x"})
    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash(MAZE_BLOCK)


@pytest.mark.sweep
def test_the_zone_effects_are_for_a_line_type_on_a_tile_edge():
    """D101: the entrance and the exit are Line element types placed on a tile edge (placement wall)."""
    door = {**BASE, "league": "line", "placement": "wall"}
    assert validate_type({**door, "effects": {"zone_entrance": True}})["effects"]["zone_entrance"]
    for bad in (
        {**door, "placement": "icon"},  # not on an edge
        {**door, "league": "maze"},  # not a Line type
        {**door, "league": ""},  # no league: could land on a Maze map
    ):
        with pytest.raises(ElementTypeError, match="Evacuation zone exit is for a Line type"):
            validate_type({**bad, "effects": {"zone_exit": True}})
    # an effect the type does not have is not checked
    assert validate_type({**door, "placement": "icon"})["effects"]["zone_exit"] is False


def test_the_cognitive_rings_are_for_a_maze_type():
    rings = {
        "key": "rings",
        "kind": "rings",
        "rings": {"colours": {"K": 0}, "states": {"harmed": 0}},
    }
    assert validate_type({**BASE, "league": "maze", "fields": [rings]})["fields"][0]["kind"]
    with pytest.raises(ElementTypeError, match="rings of a cognitive target are for a Maze type"):
        validate_type({**BASE, "league": "line", "fields": [rings]})


@pytest.mark.parametrize("league", ["line", "maze"])
def test_a_league_is_offered_exactly_the_effects_and_roles_its_type_may_have(league):
    """D102: every effect and role the form offers for a league is accepted on a placement where it
    is valid, and every one it hides is refused on every placement."""
    offered_effects = {e["name"] for e in effects_for(league)}
    offered_roles = {r["name"] for r in roles_for(league)}
    base = {**BASE, "league": league}
    for name in EFFECTS:
        for placement in PLACEMENTS:
            doc = {**base, "placement": placement, "effects": {name: True}}
            valid = name in offered_effects and placement in EFFECT_SCOPE[name]["placements"]
            if valid:
                assert validate_type(doc)["effects"][name]
            else:
                with pytest.raises(ElementTypeError):
                    validate_type(doc)
    for name in ROLES:
        for placement in PLACEMENTS:
            doc = {**base, "placement": placement, "role": name}
            if name in offered_roles and placement in ROLE_SCOPE[name]["placements"]:
                assert validate_type(doc)["role"] == name
            else:
                with pytest.raises(ElementTypeError):
                    validate_type(doc)
    assert (
        offered_effects
        == {
            "line": {"ends_stretch", "zone_entrance", "zone_exit"},
            "maze": {"no_entry", "ends_stretch"},
        }[league]
    )
    assert offered_roles == ({"start"} if league == "maze" else set())


@pytest.mark.sweep
def test_the_floor_change_is_the_one_built_in_type():
    assert set(BUILTIN_TYPES) == {"floor_change"}
    assert BUILTIN_TYPES["floor_change"]["fields"][0]["key"] == "to"
    assert all(t["source"] == "builtin" for t in BUILTIN_TYPES.values())


@pytest.mark.sweep
def test_a_role_is_kept_and_belongs_to_a_whole_tile():
    assert validate_type({**BASE, "placement": "fill", "role": "start"})["role"] == "start"
    assert validate_type(BASE)["role"] == ""
    assert validate_type({**BASE, "role": "mascot"})["role"] == "mascot"  # a role we lack is kept
    with pytest.raises(ElementTypeError, match="start sits on a whole tile"):
        validate_type({**BASE, "role": "start"})  # a corner placement


@pytest.mark.sweep
def test_the_start_is_a_seeded_type_with_the_role_and_no_flags():
    start = seed_types("maze")["start"]
    assert (start["role"], start["placement"], start["group"]) == ("start", "fill", "Maze common")
    assert start["link"] is None and not any(start["effects"].values())


@pytest.mark.sweep
@pytest.mark.parametrize("league", ["maze", "line"])
def test_every_seed_type_is_valid_and_belongs_to_a_group(league):
    seeds = seed_types(league)
    assert seeds and all(t["group"] and t["league"] == league for t in seeds.values())
    assert all(validate_type(t) == t for t in seeds.values())


@pytest.mark.sweep
def test_the_seeds_say_what_the_algorithms_read_by_effect_and_link():
    maze, line = seed_types("maze"), seed_types("line")
    assert maze["black"]["effects"]["no_entry"] and maze["black"]["placement"] == "fill"
    assert line["checkpoint"]["effects"]["ends_stretch"] and line["checkpoint"]["link"] is None
    assert (
        line["zone_entrance"]["effects"]["zone_entrance"]
        and line["zone_entrance"]["placement"] == "wall"
    )
    assert (
        line["zone_exit"]["effects"]["zone_exit"]
        and not line["zone_exit"]["effects"]["zone_entrance"]
    )
    assert maze["phi"]["link"] == {
        "input": "in_victims",
        "values": {"state": "harmed", "type": "smiley"},
    }
    assert maze["cognitive"]["fields"][0]["decides"] == "state"
    assert (
        maze["phi"]["group"] == "Maze victims 2026"
        and maze["smiley"]["group"] == "Maze victims 2027"
    )
