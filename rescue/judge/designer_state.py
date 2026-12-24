"""What the judge screen designer works with: the bundle of a draft, the links a block
may take, the targets of a control's rules and the Checks (Must fix, To do, Note). Everything the
page's script shows comes from here, so the tile, the Rules page's strip and the Checks count the
same To dos (:func:`rescue.judge.screen.todos`). One finding exists only in the browser, because only a browser can
measure it: the Must fix of a clock tile smaller than its content (``D.Layouts.sizeChecks``)."""

from __future__ import annotations

from collections.abc import Sequence

from django.urls import reverse

from core.rule_graph.catalogue import list_fields
from rescue.elements import copies
from rescue.judge import (
    bundle,
    flow_checks,
    flow_rules,
    flow_share,
    flows,
    review_fit,
    screen,
    stretch_checks,
    tiles,
)
from rescue.judge.flow_share import bare_rules
from rescue.maps import model as map_model
from rescue.rules.layout import check as layout_check
from rescue.rules.layout import score_rules
from rescue.rules.layout.starter import starter
from rescue.rules.models import RescueStageRules
from rescue.rules.service import clock_node, rule_set_for

NUMBER_FIELDS = ("count", "capped", "number")


def link_key(link: dict) -> str:
    """The same string for the same link whatever the order of its keys (JSON stores them sorted).
    A link to an element type is that type alone: the input the judge's page adds is not part of it."""
    if "element_type" in link:
        link = {"element_type": link["element_type"]}
    return "|".join(link.get(k, "") for k in ("input", "field", "control", "element_type"))


def _name(node: dict) -> str:
    return node.get("label") or node["id"]


def link_choices(targets: screen.Targets) -> list[dict]:
    """Everything a link can point at, each with what it is (:meth:`Targets.what`) and its group:
    ``types`` (element types on the map), ``inputs`` (rule inputs not on the map) or ``controls``.
    The script offers a block the ones that fit its kind (``screen.FITS``). A ``types`` choice has
    ``kinds``: the block kinds whose input the type fills
    fits (a checkbox for a Yes/No input, a counter for a number)."""
    out = []

    def add(link, group, label, note="", title="", **more):
        if (what := targets.what(link)) is not None:
            out.append(
                {
                    "key": link_key(link),
                    "link": link,
                    "what": what,
                    "group": group,
                    "label": label,
                    "title": title or label,  # what a new block made from it is called
                    "note": note,
                    **more,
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
            kinds=[
                kind
                for kind in ("checkbox", "counter")
                if screen.fits(kind, {"element_type": tid}, targets)
            ],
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


def time_inputs(targets: screen.Targets) -> list[dict]:
    """The graph's Time inputs, in graph order: what the clock can be linked to. ``default``: the one
    a clock with no link fills (:func:`rescue.rules.service.clock_node`)."""
    first = clock_node({"nodes": [{**n, "id": i} for i, n in targets.nodes.items()]}) or {}
    return [
        {
            "id": ident,
            "label": _name(node),
            "limit": (node.get("settings") or {}).get("limit"),
            "default": ident == first.get("id"),
        }
        for ident, node in targets.nodes.items()
        if node["type"] == "time"
    ]


def builtin_controls(definition: dict) -> list[str]:
    """The controls the rules themselves have (the starter's): the designer never removes them."""
    return list(starter(definition)["controls"])


def label_checks(layout: dict) -> list[dict]:
    """The Must fix of a block with nothing to read."""
    found = []
    for b in layout["blocks"]:
        if not b["label"].strip():
            what = "instruction has no text" if b["kind"] == "text" else "block has no label"
            found.append(
                {
                    "level": "must",
                    "text": f"{'An' if b['kind'] == 'text' else 'A'} {what}.",
                    "sel": f"blk:{b['id']}#label",
                }
            )
    return found


def _place_ref(layout: dict, block_id: str) -> str:
    """The tile ref that puts block ``block_id`` on a page: its group's (the slot's, for a group a switch
    draws in another's tile), or its own."""
    group = next((g for g in layout["groups"] if block_id in g["members"]), None)
    return f"g:{flows.root_slot(layout, group['id'])}" if group else f"b:{block_id}"


def _rule_problems(layout: dict, targets: screen.Targets, league: str) -> list[dict]:
    """What the score actions of the flows cannot be turned into score rules for: the flows' own
    failure (:class:`flow_rules.FlowError`) or a compiled rule the rule set would refuse."""
    try:
        rules = flow_rules.compile(layout, targets)
    except flow_rules.FlowError as error:
        sel = f"node:{error.flow}:{error.node}" if error.flow and error.node else "flow:run"
        return [{"level": "must", "text": str(error), "sel": sel}]
    return flow_checks.rule_checks(layout, rules, targets, league)


def _type_urls(stage) -> dict[str, str]:
    """Where each of the stage's element types is edited: its page under the stage's first map
    (empty while the stage has no map)."""
    first = stage.rescue_maps.order_by("pk").first()
    if first is None:
        return {}
    kwargs = {
        "slug": stage.league.tournament.slug,
        "abbrev": stage.league.abbrev,
        "pk": stage.pk,
        "map_pk": first.pk,
    }
    return {
        row.document["id"]: reverse(
            "rescue:stage_map_element_type_edit", kwargs={**kwargs, "element": row.pk}
        )
        for row in copies.rows(stage)
    }


def checks(
    layout: dict,
    targets: screen.Targets,
    league: str,
    docs: Sequence[dict] = (),
    type_urls: dict[str, str] | None = None,
    *,
    entry: bool = False,
) -> list[dict]:
    """Must fix / To do / Note of a linked ``layout`` under ``targets`` (``league``: ``line`` or
    ``maze``; ``docs``: the stage's map documents, ``type_urls``: :func:`_type_urls`):
    ``{level, text, sel}``, ``sel`` where a click on the Check goes and shows the problem
    (``blk:<id>``, ``grp:<id>`` and ``#<field>`` after one of them: the field to focus;
    ``np:<input>``, ``node:<flow key>:<node id>``, ``flow:<flow key>``, ``pal:<tile ref>[@<device>/<page>]``
    the block or group chip of the Screen tab's palette) or None (nothing in the designer
    fixes it). A Check about an element type placed on a map that feeds no rule input has no ``sel``
    but an ``href``: that element type's edit page. Save is refused while a Must fix is open. A tile arrangement the site would refuse never
    gets here: :func:`screen.read` refuses it first."""
    found = label_checks(layout) + flow_checks.flow_checks(layout, league=league, targets=targets)
    found += _rule_problems(layout, targets, league)
    if league == "line":
        found += stretch_checks.checks(layout, targets, docs, entry=entry, type_urls=type_urls)
    holders = {}
    for b in layout["blocks"]:
        if b["link"] and "control" in b["link"]:
            holders.setdefault(b["link"]["control"], b["id"])
    for cid, control in targets.controls.items():
        for p in layout_check.must_fix(
            layout_check._check_controls({"controls": {cid: control}}, targets.nodes)
        ):
            found.append(
                {
                    "level": "must",
                    "text": p.message,
                    "sel": f"blk:{holders[cid]}"
                    if cid in holders
                    else None,  # the rules' own: no block
                }
            )
    todos = screen.todos(layout, targets, docs)
    for t in todos.inputs:
        # a block already linked to the input is placed on a page; else a new block gets made
        sel = f"pal:{_place_ref(layout, t['block'])}" if "block" in t else f"np:{t['id']}"
        found.append({"level": "todo", "text": t["text"], "sel": sel})
    found += [
        {"level": "todo", "text": t["text"], "sel": f"blk:{t['id']}#link"} for t in todos.blocks
    ]
    found += [
        {"level": "todo", "text": t["text"], "sel": None, "href": (type_urls or {}).get(t["id"])}
        for t in todos.types
    ]
    for p in layout_check._check_controls({"controls": targets.controls}, targets.nodes):
        if p.level == layout_check.NOTE:
            found.append({"level": "note", "text": p.message, "sel": None})
    for g in layout["groups"]:
        if not g["members"]:
            found.append(
                {
                    "level": "note",
                    "text": f"The group {g['label'] or g['id']} has no blocks yet.",
                    "sel": f"grp:{g['id']}#members",
                }
            )
    for p in screen.partly_placed(layout):
        found.append(
            {
                "level": "note",
                "text": (
                    f"{p['label'] or p['id']} is on the {tiles.PAGE_NAMES[p['page']]} page, "
                    f"but not for {', '.join(p['missing'])}."
                ),
                "sel": f"pal:{'b' if p['kind'] == 'blk' else 'g'}:{p['id']}@{p['devices'][0]}/{p['page']}",
            }
        )
    return found


def review_checks(stage, layout: dict, targets: screen.Targets) -> list[dict]:
    """The Review page's one-screen Checks against each map of ``stage`` (D134)."""
    return review_fit.checks(layout, targets, bundle.review_facts(stage, targets))


def facts_info(built: dict) -> dict:
    """What facts of the map the stage has for the flows to read: ``{"kind": bool (tiles have a kind),
    "stretches": n | None (Line: the stretches of the route), "tiles": bool (Maze: the judge picks a
    tile)}``."""
    found = built["map"]
    if not found:
        return {"kind": False, "stretches": None, "tiles": False}
    if built["league"] == "maze":
        return {"kind": True, "stretches": None, "tiles": True}
    return {"kind": False, "stretches": len(found["rounds"]), "tiles": False}


def _others_note(stage, screen_doc: dict, targets: screen.Targets, rules: list[dict]) -> list[dict]:
    """A Note when the rule set's score ``rules`` hold some that this screen's own flows do not make
    but another stage's screen does (they score this stage's runs too)."""
    found = []
    try:
        mine = bare_rules(flow_rules.compile(screen_doc, targets))
    except flow_rules.FlowError:
        return found
    held = flow_share.owned_by_others(stage, rule_set_for(stage), targets.controls)
    extra = {  # the actions (one may make several rules) that only another stage's screen has
        (k, n)
        for r in rules
        if bare_rules([r])[0] not in mine
        for k, n in held
        if flow_share.owns(r["id"], k, n)
    }
    if extra:
        many = len(extra) != 1
        found.append(
            {
                "level": "note",
                "text": (
                    f"Another stage on these rules adds {len(extra)} score action"
                    f"{'s' if many else ''}; they apply to this stage too."
                ),
                "sel": "flow:run",
            }
        )
    return found


def _off_rules_todos(stage, screen_doc: dict, targets: screen.Targets) -> list[dict]:
    """A To do for each score action of the screen that the rules in force do not do, although
    nobody changed it: the stage's rule set was switched or updated (D108). It says what a Save does."""
    rule_set = rule_set_for(stage)
    old = screen.read(screen.for_stage(stage).layout, targets.controls, stage.stage_type)
    try:
        mine = flow_rules.compile(screen_doc, targets)
    except flow_rules.FlowError:
        return []  # a Must fix of its own
    held = bare_rules(rule_set.effective_layout().get("score_rules"))
    off = flow_share.off_rules(
        old,
        screen_doc,
        mine,
        held,
        lambda: flow_share._siblings(stage, rule_set, targets.controls),
    )
    made = flow_share.rules_by_action(screen_doc, mine)
    found = []
    for (key, node_id), other in off.items():
        rule = made[key, node_id][0]
        amount = score_rules.amount_key(rule["op"])
        theirs = next(
            (r[amount] for r in held if flow_share.slot(r) == flow_share.slot(rule)), None
        )
        text = (
            "The rules in force do not have this score action."
            if theirs is None
            else f"This score action says {rule[amount]}; the rules in force say {theirs}."
        )
        fix = "remove" if theirs is None else "change"
        text += (
            f" {other} agrees with the rules: {fix} the action to match."
            if other
            else f" Saving the judge screen writes it into the rules; to keep them, {fix} the "
            "action to match first."
        )
        found.append({"level": "todo", "text": text, "sel": f"node:{key}:{node_id}"})
    return found


def shared_with(stage) -> list[str]:
    """The other stages that score with this stage's rule set, as ``<league> · <stage>``: what a
    score action edited here changes for them too."""
    links = RescueStageRules.objects.filter(rule_set=rule_set_for(stage)).exclude(stage=stage)
    return [
        f"{link.stage.league.abbrev} · {link.stage.name}"
        for link in links.select_related("stage__league").order_by("stage_id")
    ]


def state(stage, draft: dict | None = None, map_pk: int | None = None) -> dict:
    """Everything the designer draws for ``stage``: the stored screen, or ``draft`` (``{"layout": a
    read screen, "controls": clean controls, "score_rules": what its flows compile to}``) in its
    place, on the stage's map ``map_pk`` (default: its first)."""
    built = bundle.build(stage, draft=draft, map_pk=map_pk)
    docs = [map_model.load(m) for m in stage.rescue_maps.order_by("pk")]
    if built["map"]:  # the preview and Try it lay the map builder's picture under the tiles
        built["map"]["png"] = (
            reverse(
                "rescue:stage_map_png",
                kwargs={
                    "slug": stage.league.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                    "map_pk": built["map"]["id"],
                },
            )
            + "?detail=2"  # sharp on a tablet, as the judge's page draws it
        )
    targets = screen.targets_for(stage)
    targets.controls = built["controls"]
    return {
        "bundle": built,
        "maps": [
            {"id": m.pk, "name": m.name or f"Map {m.pk}"} for m in stage.rescue_maps.order_by("pk")
        ],
        "choices": link_choices(targets),
        "fits": {kind: sorted(what) for kind, what in screen.FITS.items()},
        "entries": {kind: list(entries) for kind, entries in screen.ENTRIES.items()},
        "time_inputs": time_inputs(targets),
        "rounds": targets.rounds(),
        "rule_targets": rule_targets(targets),
        "checks": checks(
            built["screen"],
            targets,
            built["league"],
            docs,
            _type_urls(stage),
            entry=built["entry"],
        )
        + review_checks(stage, built["screen"], targets)
        + _others_note(stage, built["screen"], targets, built["score_rules"])
        + _off_rules_todos(stage, built["screen"], targets)
        + (draft or {}).get("blocked", []),
        "facts_info": facts_info(built),
        "flow_sources": flows.sources_json(built["league"]),
        "shared_with": shared_with(stage),
    }


def library_state(rule_set, league: str, entry: bool, layout: dict) -> dict:
    """What the designer draws for a library template: ``layout`` (a read screen with its links
    empty) on the site's default ``rule_set`` for its league, no map and nothing to link. Same keys
    as :func:`state`; the To dos, the link choices and every Check about links are empty (a template
    links nothing, D109): only the Must fix of the document itself stay."""
    built = bundle.build_for_rules(rule_set, league, entry, layout)
    targets = screen.Targets.of(rule_set.definition, rule_set.effective_layout(), league=league)
    return {
        "bundle": built,
        "choices": [],
        "fits": {kind: sorted(what) for kind, what in screen.FITS.items()},
        "entries": {kind: list(entries) for kind, entries in screen.ENTRIES.items()},
        "time_inputs": time_inputs(targets),
        "rounds": targets.rounds(),
        "rule_targets": rule_targets(targets),
        "checks": label_checks(layout)
        + flow_checks.flow_checks(layout, league=league, linked=False)
        + review_fit.checks(screen.link(layout, targets), targets, []),
        "facts_info": facts_info(built),
        "flow_sources": flows.sources_json(league),
        "shared_with": [],
    }
