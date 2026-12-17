"""What the judge screen designer works with: the bundle of a draft, the links an element or chip
may take, the targets of a control's rules and the Checks (Must fix, To do, Note). Everything the
page's script shows comes from here, so the tile, the Rules page's strip and the Checks count the
same To dos (:func:`rescue.judge.screen.todos`)."""

from __future__ import annotations

from core.rule_graph.catalogue import list_fields
from rescue.judge import bundle, screen
from rescue.rules.layout import check as layout_check
from rescue.rules.layout.starter import starter

NUMBER_FIELDS = ("count", "capped", "number")


def link_key(link: dict) -> str:
    """The same string for the same link whatever the order of its keys (JSON stores them sorted)."""
    return "|".join(link.get(k, "") for k in ("input", "field", "control", "element_type"))


def _name(node: dict) -> str:
    return node.get("label") or node["id"]


def link_choices(targets: screen.Targets) -> list[dict]:
    """Everything a link can point at, each with what it is (:meth:`Targets.what`) and its group:
    ``types`` (element types on the map), ``inputs`` (rule inputs not on the map) or ``controls``.
    The script offers an element the ones that fit its kind (``screen.FITS``) and a chip the ones
    that fit a chip."""
    out = []

    def add(link, group, label, note="", title=""):
        if (what := targets.what(link)) is not None:
            out.append(
                {
                    "key": link_key(link),
                    "link": link,
                    "what": what,
                    "group": group,
                    "label": label,
                    "title": title or label,  # what a new element made from it is called
                    "note": note,
                }
            )

    for ident, node in targets.nodes.items():
        add({"input": ident}, "inputs", _name(node))
        if node["type"] == "list":
            for f in list_fields(node):
                label = f.get("label") or f["key"]
                add(
                    {"input": ident, "field": f["key"]},
                    "inputs",
                    f"{label} · {_name(node)}",
                    title=label,
                )
    for tid, doc in targets.types.items():
        fed = targets.nodes.get((doc.get("link") or {}).get("input"))
        add(
            {"element_type": tid},
            "types",
            doc.get("name") or tid,
            f"fills {_name(fed)}" if fed else "fills nothing",
        )
    for cid, control in targets.controls.items():
        add({"control": cid}, "controls", control.get("label") or cid)
    return out


def rule_targets(targets: screen.Targets) -> list[dict]:
    """What a control's rule may add to or set: a count, or a number field of a list. A field every
    stretch list has (Lack of progress) is one target (``round``): a rule on it is written for each
    of ``inputs``."""
    rounds = targets.rounds()
    out, seen = [], set()
    for ident, node in targets.nodes.items():
        if targets.inputs.get(ident, {}).get("enter") == "derived":
            continue
        settings = node.get("settings") or {}
        if node["type"] in ("count", "capped"):
            out.append(
                {
                    "input": ident,
                    "field": None,
                    "label": _name(node),
                    "round": False,
                    "inputs": [ident],
                    "min": settings.get("min"),
                    "max": settings.get("max"),
                    "per_round_only": False,
                }
            )
        elif node["type"] == "list":
            sides = targets.inputs.get(ident, {}).get("fields") or {}
            for f in list_fields(node):
                if f["kind"] not in NUMBER_FIELDS or sides.get(f["key"], "judge") != "judge":
                    continue  # a field the map fills (the tiles of a stretch) is nobody's to change
                label = f.get("label") or f["key"]
                if ident in rounds:
                    if f["key"] in seen:
                        continue
                    seen.add(f["key"])
                    holders = [
                        i
                        for i in rounds
                        if f["key"] in {g["key"] for g in list_fields(targets.nodes[i])}
                    ]
                    entry = {"label": label, "round": True, "inputs": holders}
                else:
                    entry = {"label": f"{label} · {_name(node)}", "round": False, "inputs": [ident]}
                out.append(
                    {
                        "input": ident,
                        "field": f["key"],
                        "min": f.get("min"),
                        "max": f.get("max"),
                        # a field belongs to a stretch's row: only a question asked per round reaches it
                        "per_round_only": True,
                    }
                    | entry
                )
    return out


def builtin_controls(definition: dict) -> list[str]:
    """The controls the rules themselves have (the starter's): the designer never removes them."""
    return list(starter(definition)["controls"])


def checks(layout: dict, targets: screen.Targets) -> list[dict]:
    """Must fix / To do / Note of a linked ``layout`` under ``targets``: ``{level, text, sel}``,
    ``sel`` the region a click selects (``el:<id>``, ``chip:<id>``, ``np:<input>``) or None."""
    found = []
    for e in layout["elements"]:
        if not e["label"].strip():
            what = "instruction has no text" if e["kind"] == "text" else "element has no label"
            found.append({"level": "must", "text": f"An {what}.", "sel": f"el:{e['id']}"})
    holders = {}
    for e in layout["elements"]:
        if e["link"] and "control" in e["link"]:
            holders.setdefault(e["link"]["control"], e["id"])
    for cid, control in targets.controls.items():
        for p in layout_check.must_fix(
            layout_check._check_controls({"controls": {cid: control}}, targets.nodes)
        ):
            found.append(
                {
                    "level": "must",
                    "text": p.message,
                    "sel": f"el:{holders[cid]}" if cid in holders else None,
                }
            )
    todos = screen.todos(layout, targets)
    for items, prefix in ((todos.inputs, "np"), (todos.elements, "el"), (todos.chips, "chip")):
        found += [{"level": "todo", "text": t["text"], "sel": f"{prefix}:{t['id']}"} for t in items]
    for p in layout_check._check_controls({"controls": targets.controls}, targets.nodes):
        if p.level == layout_check.NOTE:
            found.append({"level": "note", "text": p.message, "sel": None})
    return found


def todos_json(todos: screen.Todos) -> dict:
    return {
        "count": todos.count,
        "sentence": todos.sentence(),
        "inputs": todos.inputs,
        "elements": todos.elements,
        "chips": todos.chips,
    }


def state(stage, draft: dict | None = None) -> dict:
    """Everything the designer draws for ``stage``: the stored screen, or ``draft`` (``{"layout": a
    read screen, "controls": clean controls}``) in its place."""
    built = bundle.build(stage, draft=draft)
    targets = screen.targets_for(stage)
    targets.controls = built["controls"]
    found = screen.todos(built["screen"], targets)
    return {
        "bundle": built,
        "choices": link_choices(targets),
        "fits": {kind: sorted(what) for kind, what in screen.FITS.items()},
        "entries": {kind: list(entries) for kind, entries in screen.ENTRIES.items()},
        "rounds": targets.rounds(),
        "rule_targets": rule_targets(targets),
        "todos": todos_json(found),
        "checks": checks(built["screen"], targets),
    }
