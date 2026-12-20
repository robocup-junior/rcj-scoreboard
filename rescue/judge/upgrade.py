"""Reading an old judge screen as the current one. :func:`rescue.judge.screen.read` calls
:func:`v1_to_v2` for a version 1 document (pages with sections, elements) and :func:`v2_to_v3` for a
version 2 one (groups with ``repeat`` and ``show``); nothing else reads the old formats.

Version 1 to 2:

* an element becomes a block; a section with elements becomes a group named after it (an empty
  section is dropped); a group that holds something asked per round is repeated per stretch, any
  other is drawn once; ``show`` carries over;
* the arrangements come from :func:`rescue.judge.layouts.default_layouts`, each group on the page of
  its section.

Version 2 to 3: ``repeat`` and ``show`` of a group become the Run flow (a loop over the stretches or
once, feeding a ``show`` action of the group; ``last_round`` also needs "this is the last stretch"),
and the rules of the rule set's controls whose block sits in a group become that group's flow
(``advance`` is a screen action, the others score actions). The rules are read from ``controls`` when
the caller has the rule set's; a document that comes with flows keeps them.

Version 3 flows made while the *is* node still had a choice hold ``op: "isnot"``. :func:`rescue.judge.screen.read`
reads those through :func:`rescue.judge.flows.upgrade_is_not`: *is not X* becomes *is* the other value of a
two-valued source (a question, the zone), and *is X* followed by a *not* node for a source with more values
(a tile's kind). The version number stays 3; the next save stores the new form.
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


def v1_to_v2(data: dict) -> dict:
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
    doc = {"blocks": blocks, "groups": groups, "repeats": {g["id"]: g["repeat"] for g in groups}}
    return {
        "format": data["format"],
        "version": 2,
        "blocks": blocks,
        "groups": groups,
        "chips": data.get("chips", []),
        "layouts": layouts.default_layouts(doc, pages),
    }


# --- version 2 to 3 -----------------------------------------------------------------------------

REPEATS = ("once", "stretch")
STEP_X, STEP_Y = 235, 110  # where the nodes of an upgraded flow sit in the editor


class _Flow:
    """Builds a flow with ids ``<prefix>1``, ``<prefix>2``, ..."""

    def __init__(self, prefix: str):
        self.prefix, self.nodes, self.links = prefix, [], []

    def add(self, type_: str, col: int, row: float, **fields) -> str:
        ident = f"{self.prefix}{len(self.nodes) + 1}"
        node = {"id": ident, "type": type_, "x": 10 + col * STEP_X, "y": int(20 + row * STEP_Y)}
        self.nodes.append({**node, **fields})
        return ident

    def link(self, a: str, b: str) -> None:
        self.links.append({"from": a, "to": b})

    def done(self) -> dict:
        return {"nodes": self.nodes, "links": self.links}


def _run_flow(groups: list[dict]) -> dict:
    flow = _Flow("r")
    loops: dict[str, str] = {}
    row = 0.0
    for g in groups:
        over, until = ("stretches", "end") if g["repeat"] == "stretch" else ("once", "sign")
        if over not in loops:
            loops[over] = flow.add("loop", 0, len(loops) * 3 + 0.0, over=over, until=until)
        act = flow.add(
            "act", 3 if g["show"] == "last_round" else 1, row, do="show", tgt=f"g:{g['id']}"
        )
        if g["show"] == "last_round":
            last = flow.add("src", 0, row + 1, key="r_last")
            yes = flow.add("cond", 1, row + 1, val="yes")
            both = flow.add("and", 2, row)
            flow.link(last, yes)
            flow.link(yes, both)
            flow.link(loops[over], both)
            flow.link(both, act)
            row += 2
        else:
            flow.link(loops[over], act)
            row += 1
    return flow.done()


def _control_flows(groups: list[dict], blocks: list[dict], controls: dict) -> dict:
    """The flow of each group (``run`` for a block in no group) holding the rules of the controls
    whose block sits in it."""
    group_of = {m: g["id"] for g in groups for m in g["members"]}
    flows: dict[str, _Flow] = {}
    for cid, control in controls.items():
        rules = [
            r
            for r in control.get("when") or []
            if isinstance(r, dict) and r.get("do") and not r.get("mirror")  # a mirror is no rule
        ]
        block = next(
            (
                b
                for b in blocks
                if (b.get("link") or {}) == {"control": cid}
                or (b.get("link") is None and b["id"] == cid)
            ),
            None,
        )
        if block is None or not rules:
            continue
        flow = flows.setdefault(group_of.get(block["id"], "run"), _Flow("n"))
        row = len(flow.nodes) / 3
        source = flow.add("src", 0, row, key="answer", block=block["id"])
        # the conditions first, then what they do: the ids come out as the bundled templates' have
        conds = []
        for rule in rules:
            if isinstance(rule.get("is"), bool):
                cond = flow.add("cond", 1, row, val="yes" if rule["is"] else "no")
                flow.link(source, cond)
                conds.append((cond, rule))
                row += 1
        for cond, rule in conds:
            for action in rule["do"]:
                if act := _action(action, control):
                    flow.link(cond, flow.add("act", 2, row, **act))
                    row += 1
            row += 0.5
    return {key: f.done() for key, f in flows.items()}


def _action(action: dict, control: dict) -> dict | None:
    op = action.get("op")
    if op == "advance":
        return {"do": "advance"}
    if op not in ("add", "set", "at_least") or not isinstance(action.get("input"), str):
        return None
    field = action.get("field")
    return {
        "do": {"add": "add", "set": "set", "at_least": "raise"}[op],
        "tgt": f"i:{action['input']}" + (f".{field}" if field else ""),
        "scope": "stretch" if field and control.get("per") == "round" else "run",
        "n": action.get("n" if op == "add" else "value"),
    }


def _append(flow: dict, more: dict) -> None:
    """Add the nodes and links of ``more`` to ``flow`` under ids that are free, below its nodes."""
    taken = {n["id"] for n in flow["nodes"]}
    below = max((n["y"] for n in flow["nodes"]), default=-STEP_Y) + STEP_Y
    names = {}
    for n in more["nodes"]:
        ident, number = n["id"], 1
        while ident in taken:
            number += 1
            ident = f"{n['id']}_{number}"
        taken.add(ident)
        names[n["id"]] = ident
        flow["nodes"].append({**n, "id": ident, "y": n["y"] + below})
    flow["links"] += [{"from": names[k["from"]], "to": names[k["to"]]} for k in more["links"]]


def v2_to_v3(data: dict, controls: dict | None = None) -> dict:
    """``data`` (a version 2 document) as an unvalidated version 3 one. A malformed group is left
    for the reader's checks."""
    out = {k: v for k, v in data.items() if k != "version"}
    out["version"] = 3
    groups = data.get("groups")
    if not isinstance(groups, list) or not all(
        isinstance(g, dict) and isinstance(g.get("id"), str) for g in groups
    ):
        return out
    for g in groups:
        if g.get("repeat", "once") not in REPEATS:
            raise ScreenFormatError(f"The group “{g['id']}” is repeated in a way we do not know.")
        if g.get("show", "always") not in SHOWS:
            raise ScreenFormatError(f"The group “{g['id']}” is shown at a time we do not know.")
    out["groups"] = [{k: v for k, v in g.items() if k not in ("repeat", "show")} for g in groups]
    if "flows" not in data:
        flows = {"run": _run_flow([{"repeat": "once", "show": "always", **g} for g in groups])}
        blocks = data.get("blocks") if isinstance(data.get("blocks"), list) else []
        if controls and all(isinstance(b, dict) and isinstance(b.get("id"), str) for b in blocks):
            extra = _control_flows(out["groups"], blocks, controls)
            if "run" in extra:  # a control whose block is in no group: beside the Run flow's nodes
                _append(flows["run"], extra.pop("run"))
            flows |= extra
        out["flows"] = flows
    return out
