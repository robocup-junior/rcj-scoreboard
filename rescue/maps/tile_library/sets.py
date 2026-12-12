"""Which tile designs a rule set can use, and what a design's attributes become under it.

The organizer's rule (D45): a design belongs to the library rule sets it is tagged with. Inside a
tournament a map takes a tile set and every pre-configured attribute (``attrs``: element type id ->
whole number) is checked against the stage's rule set: an attribute whose type the layout has and
a rule input scores is kept (linked); the others are cleared, each with a note. With no rule set
(the public builder) every design is usable, every attribute is kept and there are no notes.
Pure: no database, so the browser builder can run the same rule on the data in a map's file.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rescue.rules.layout import element_types as et

NOT_AVAILABLE = "not available with the current rule set"


class AttrsError(ValueError):
    """The attributes are not ``{element type id: whole number >= 0}``; the message is a sentence."""


def canonical_attrs(attrs) -> dict[str, int]:
    """``attrs`` without the zeros, or :class:`AttrsError`."""
    if not isinstance(attrs, dict):
        raise AttrsError("Attributes are a list of element type ids with a whole number each.")
    out = {}
    for key, value in attrs.items():
        if not isinstance(key, str) or not key:
            raise AttrsError("An attribute needs an element type id.")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AttrsError(f"{key}: use a whole number, 0 or more.")
        if value:
            out[key] = value
    return out


@dataclass(frozen=True)
class Cleared:
    type_id: str
    name: str
    count: int

    @property
    def note(self) -> str:
        return f"{self.name}: {NOT_AVAILABLE}"


@dataclass(frozen=True)
class Linked:
    kept: dict[str, int]
    cleared: list[Cleared] = field(default_factory=list)

    @property
    def notes(self) -> list[str]:
        return [c.note for c in self.cleared]


def scoring_types(layout: dict) -> dict[str, dict]:
    """The element types of ``layout`` that feed a rule input, by id."""
    return {
        t["id"]: t
        for t in layout.get("element_types", [])
        if (t.get("scored_by") or {}).get("input")
    }


def attribute_name(type_id: str, layout: dict | None = None) -> str:
    """The plain name of an attribute: the layout's, else the built-in Line type's, else its id."""
    found = {t["id"]: t for t in (layout or {}).get("element_types", [])}.get(type_id)
    found = found or et.BUILTIN["line"]().get(type_id)
    return found["name"] if found else type_id


def usable_designs(designs, rule_set) -> list:
    """The ``designs`` a map under ``rule_set`` may use. A design is tagged with library rule sets,
    and a stage's rule set is a copy of one (``source``), so either matches. ``rule_set`` None (no
    rule set to check): every design."""
    if rule_set is None:
        return list(designs)
    wanted = {rule_set.pk, rule_set.source_id} - {None}
    return [d for d in designs if wanted & {r.pk for r in d.rule_sets.all()}]


def link_attrs(design, layout: dict | None) -> Linked:
    """The attributes of ``design`` (a row or the dict embedded in a map's file) under ``layout``:
    the kept ones and the cleared ones with their notes. ``layout`` None keeps them all."""
    attrs = design["attrs"] if isinstance(design, dict) else design.attrs
    attrs = canonical_attrs(attrs)
    if layout is None:
        return Linked(kept=attrs)
    available = scoring_types(layout)
    kept = {k: v for k, v in attrs.items() if k in available}
    cleared = [Cleared(k, attribute_name(k, layout), v) for k, v in attrs.items() if k not in kept]
    return Linked(kept=kept, cleared=cleared)
