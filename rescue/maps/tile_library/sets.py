"""What a design's links become under a stage's rules.

Every per-tile link of a design (``links``: ``[{"input": rule set input id, "count": whole number}]``)
is checked against the stage's rule set: a link to an input the rules have is kept; the others are
cleared, each with a note. With no rule set (the public builder) every link is kept and there are no
notes. Pure: no database, so the browser builder can run the same rule on the data in a map's file.
Which tiles a stage offers is not decided here: a stage owns its tiles
(:mod:`rescue.maps.tile_library.stage_tiles`), filtered by label, and its rules never pick one.
"""

from __future__ import annotations

from collections.abc import Container
from dataclasses import dataclass, field

from rescue.elements.schema import storable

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
        if not isinstance(link, dict) or not storable(link.get("input")) or not link["input"]:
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


def input_name(input_id: str) -> str:
    """The plain name of a linked input: its id without the ``in_`` and capitalized (a rule set that
    lost the input cannot name it)."""
    return input_id.removeprefix("in_").replace("_", " ").capitalize()


def link_attrs(design, inputs: Container[str] | None) -> Linked:
    """The links of ``design`` (a row or the dict embedded in a map's file) under rules with
    ``inputs`` (their ids): the kept ones and the cleared ones with their notes. None keeps them all."""
    links = canonical_links(design.get("links", []) if isinstance(design, dict) else design.links)
    if inputs is None:
        return Linked(kept=links)
    kept = [link for link in links if link["input"] in inputs]
    cleared = [
        Cleared(link["input"], input_name(link["input"]), link["count"])
        for link in links
        if link["input"] not in inputs
    ]
    return Linked(kept=kept, cleared=cleared)
