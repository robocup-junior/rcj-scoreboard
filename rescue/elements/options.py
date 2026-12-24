"""The options of an element type (shape 57): what an organizer picks from for a placement.

A type of :mod:`rescue.elements.schema` may hold ``options``, each ``{"id", "name", "values",
"none", "icon"}``; a placement names one in ``element["option"]``. ``values`` are what that option
gives the rules, ``none`` an option that scores nothing. An option whose icon is ``rings`` is a
cognitive target: its ``sum`` (or ``"other"``) says which rings it stands for. The browser has the
same functions (``static/js/rescue_editor_doc.js``).
"""

from __future__ import annotations

from types import SimpleNamespace

from rescue.maps.rings import ring_pattern

_LOWEST = SimpleNamespace(choice=min)


def option_of(element_type: dict, element: dict | None) -> dict | None:
    """The option the placement names, else the type's first (None: the type has none)."""
    options = element_type.get("options") or []
    named = (element or {}).get("option")
    return next((o for o in options if o["id"] == named), options[0] if options else None)


def decided(element_type: dict) -> set[str]:
    """The list fields the type's options give: no placement attribute may say otherwise."""
    return {key for o in element_type.get("options") or () for key in o["values"]}


def has_rings(option: dict | None) -> bool:
    return bool(option and option["icon"] and option["icon"]["kind"] == "rings")


def ring_rule(element_type: dict) -> tuple[str, dict] | None:
    """The key of the type's rings attribute and the rule its options make of it: the state of a
    pattern (:func:`rescue.maps.rings.rings_state`) is the name of the option it gives."""
    field = next((f for f in element_type["fields"] if f["kind"] == "rings"), None)
    ringed = [o for o in element_type.get("options") or () if has_rings(o)]
    if field is None or not ringed:
        return None
    rule = field["rings"]
    return field["key"], {
        "colours": dict(sorted(rule["colours"].items())),
        "count": rule["count"],
        "states": {o["name"]: o["icon"]["sum"] for o in ringed if o["icon"]["sum"] != "other"},
        "other": next((o["name"] for o in ringed if o["icon"]["sum"] == "other"), ""),
    }


def rings_of(element_type: dict, option: dict, rng=None) -> list[str] | None:
    """A ring pattern that gives ``option`` (``rng``: which one; None: always the same, the lowest).
    An "other" option has its pattern even when no sum is left for it: None then."""
    key_rule = ring_rule(element_type)
    if key_rule is None or not has_rings(option):
        return None
    return ring_pattern(option["name"], rng or _LOWEST, key_rule[1])
