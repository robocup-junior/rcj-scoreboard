"""The element type schema (``rescue/elements/schema.py``) and the seed types."""

import pytest

from rescue.elements.schema import (
    EFFECT_SCOPE,
    EFFECTS,
    PLACEMENTS,
    ROLE_SCOPE,
    ROLES,
    ElementTypeError,
    effects_for,
    roles_for,
    validate_type,
)

BASE = {"id": "cone", "name": "Cone", "placement": "corner"}
MAZE_BLOCK = {**BASE, "league": "maze", "placement": "fill", "effects": {"no_entry": True}}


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
