"""Reading a version 1 judge screen (pages with sections, elements) as version 2 (blocks, groups,
arrangements). :func:`rescue.judge.screen.read` calls :func:`upgrade` for a version 1 document and
nothing else reads version 1.

* an element becomes a block; a section with elements becomes a group named after it (an empty
  section is dropped); a group that holds something asked per round is repeated per stretch, any
  other is drawn once; ``show`` carries over;
* the arrangements come from :func:`rescue.judge.layouts.default_layouts`, each group on the page of
  its section.
"""

from __future__ import annotations

from rescue.judge import layouts, tiles
from rescue.judge.screen import KINDS, ScreenFormatError

SHOWS = ("always", "last_round")
#: The group a bundled section becomes, by its id: (the v1 name, the v2 label).
RENAMED = {
    "sc_stretch": ("Every stretch", "Stretch"),
    "sc_last": ("Last stretch and evacuation zone", "Evacuation zone"),
    "sc_panel": ("Not on the map", "Panel"),
}
#: Sections whose elements are asked on every stretch of a Line route.
PER_STRETCH = ("sc_stretch",)


def check(data: dict) -> dict:
    """The sections of a version 1 document by ``(page, id)``, after checking the document; raises
    ``ScreenFormatError`` for what v1 refused."""
    pages = data.get("pages", {})
    if not isinstance(pages, dict) or not pages.keys() <= set(tiles.PAGES):
        raise ScreenFormatError("The judge screen's pages are malformed.")
    if not all(body is None or isinstance(body, dict) for body in pages.values()):
        raise ScreenFormatError("The judge screen's pages are malformed.")
    sections = {}
    for page, body in pages.items():
        for s in (body or {}).get("sections", []):
            if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"]:
                raise ScreenFormatError("A section of the judge screen has no id.")
            if s.get("show", "always") not in SHOWS:
                raise ScreenFormatError(
                    f"The section “{s['id']}” is shown at a time we do not know."
                )
            sections[(page, s["id"])] = s
    if len(sections) != sum(len((b or {}).get("sections", [])) for b in pages.values()):
        raise ScreenFormatError("Two sections of a page have the same id.")
    elements = data.get("elements", [])
    if not isinstance(elements, list):
        raise ScreenFormatError("The elements of the judge screen are malformed.")
    seen = set()
    for e in elements:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not e["id"]:
            raise ScreenFormatError("An element of the judge screen has no id.")
        if e["id"] in seen:
            raise ScreenFormatError(f"Two elements of the judge screen are called “{e['id']}”.")
        seen.add(e["id"])
        if e.get("kind") not in KINDS:
            raise ScreenFormatError(f"The element “{e['id']}” is of a kind we do not know.")
        if (e.get("page"), e.get("section")) not in sections:
            raise ScreenFormatError(f"The element “{e['id']}” is in a section that does not exist.")
    return sections


def _per_round(section_id: str, members: list[dict]) -> bool:
    # shortcut: a v1 screen does not say which questions are per round, so a field of a list
    # (Lack of progress) or the Line stretch section stands for it; the designer fixes the rest
    return section_id in PER_STRETCH or any("field" in (e.get("link") or {}) for e in members)


def upgrade(data: dict) -> dict:
    """``data`` (a version 1 document) as an unvalidated version 2 document; the caller reads it."""
    sections = check(data)
    blocks, groups, pages = [], [], {}
    taken: set[str] = set()
    for (page, sid), s in sections.items():
        members = [e for e in data.get("elements", []) if (e["page"], e["section"]) == (page, sid)]
        if not members:
            continue
        gid = sid
        while gid in taken:
            gid += "_2"
        taken.add(gid)
        name = s.get("name", "")
        old, new = RENAMED.get(sid, (None, None))
        groups.append(
            {
                "id": gid,
                "label": new if name == old else name,
                "members": [e["id"] for e in members],
                "repeat": "stretch" if _per_round(sid, members) else "once",
                "show": s.get("show", "always"),
            }
        )
        pages.setdefault(page, []).append(f"g:{gid}")
    for e in data.get("elements", []):
        block = {k: e[k] for k in ("id", "kind", "label", "enter", "link", "show_points") if k in e}
        blocks.append(block)
    doc = {"blocks": blocks, "groups": groups}
    return {
        "format": data["format"],
        "version": 2,
        "blocks": blocks,
        "groups": groups,
        "chips": data.get("chips", []),
        "layouts": layouts.default_layouts(doc, pages),
    }
