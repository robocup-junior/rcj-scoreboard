"""Which tile designs a rule set can use, and what a design's links become under it.

The organizer's rule (D68, D73): a design belongs to the library rule sets it is tagged with. Inside a
tournament a map takes a tile set and every per-tile link of a design (``links``: ``[{"input": rule
set input id, "count": whole number}]``) is checked against the stage's rule set: a link to an input
the layout has is kept; the others are cleared, each with a note. With no rule set (the public
builder) every design is usable, every link is kept and there are no notes. Pure: no database, so the
browser builder can run the same rule on the data in a map's file.
"""

from __future__ import annotations

from dataclasses import dataclass, field

NOT_AVAILABLE = "not available with the current rule set"
MAX_COUNT = 99  # a tile holds a handful of gaps or bumps; the cap keeps a typo from a huge number


class LinksError(ValueError):
    """The links are not ``[{"input": id, "count": whole number >= 1}]``; the message is a sentence."""


def canonical_links(links) -> list[dict]:
    """``links`` as ``[{"input", "count"}]`` in the given order, or :class:`LinksError`. A count of 0
    is no link and is left out; an input twice is refused."""
    if not isinstance(links, list):
        raise LinksError("Links are a list of rule set inputs with a whole number each.")
    out: dict[str, int] = {}
    for link in links:
        if (
            not isinstance(link, dict)
            or not isinstance(link.get("input"), str)
            or not link["input"]
        ):
            raise LinksError("A link needs the id of a rule set input.")
        name, count = link["input"], link.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_COUNT:
            raise LinksError(f"{name}: use a whole number, 0 to {MAX_COUNT}.")
        if name in out:
            raise LinksError(f"{name} is linked twice.")
        out[name] = count
    return [{"input": k, "count": v} for k, v in out.items() if v]


@dataclass(frozen=True)
class Cleared:
    input: str
    name: str
    count: int

    @property
    def note(self) -> str:
        return f"{self.name}: {NOT_AVAILABLE}"


@dataclass(frozen=True)
class Linked:
    kept: list[dict]
    cleared: list[Cleared] = field(default_factory=list)

    @property
    def notes(self) -> list[str]:
        return [c.note for c in self.cleared]


def input_name(input_id: str, layout: dict | None = None) -> str:
    """The plain name of a linked input: the name of the layout's element type it scores, else its id
    without the ``in_`` and capitalized (a rule set that lost the input cannot name it)."""
    for t in (layout or {}).get("element_types", []):
        if (t.get("scored_by") or {}).get("input") == input_id:
            return t["name"]
    return input_id.removeprefix("in_").replace("_", " ").capitalize()


def usable_designs(designs, rule_set) -> list:
    """The ``designs`` a map under ``rule_set`` may use. A design is tagged with library rule sets,
    and a stage's rule set is a copy of one (``source``), so either matches. ``rule_set`` None (no
    rule set to check): every design."""
    if rule_set is None:
        return list(designs)
    wanted = {rule_set.pk, rule_set.source_id} - {None}
    return [d for d in designs if wanted & {r.pk for r in d.rule_sets.all()}]


def link_attrs(design, layout: dict | None) -> Linked:
    """The links of ``design`` (a row or the dict embedded in a map's file) under ``layout``: the
    kept ones and the cleared ones with their notes. ``layout`` None keeps them all."""
    links = canonical_links(design.get("links", []) if isinstance(design, dict) else design.links)
    if layout is None:
        return Linked(kept=links)
    available = layout.get("inputs", {})
    kept = [link for link in links if link["input"] in available]
    cleared = [
        Cleared(link["input"], input_name(link["input"], layout), link["count"])
        for link in links
        if link["input"] not in available
    ]
    return Linked(kept=kept, cleared=cleared)
