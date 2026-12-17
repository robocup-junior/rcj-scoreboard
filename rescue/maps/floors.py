"""Floor changes of a map document (spec D66): the built-in ``floor_change`` element.

The element sits on the source floor, ``attrs.to`` is the target floor; the same x, y on the target
floor is its partner, derived here and never stored. So a floor change leads both ways unless the
partner tile has a floor change of its own.
"""

from __future__ import annotations

from rescue.elements.schema import FLOOR_CHANGE


def floor_links(doc: dict) -> dict[tuple[int, int, int], int]:
    """``{(x, y, z): floor}``: every tile that changes floor and the floor it leads to, the stored
    floor changes and their derived partners (a stored one wins over a partner)."""
    own = {tuple(e["tile"]): e["attrs"]["to"] for e in doc["elements"] if e["type"] == FLOOR_CHANGE}
    links = dict(own)
    for (x, y, z), to in own.items():
        links.setdefault((x, y, to), z)
    return links
