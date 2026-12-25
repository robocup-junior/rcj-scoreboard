"""The map builder pages' side of the Python: the document and environment the browser editor draws
from, and the two cards (what the judge taps on the map, the checks). A map embeds its element types,
so the cards read the document alone; the types a page offers are the stage's own."""

import copy
from typing import NamedTuple

from django.urls import reverse

from rescue.elements import embed
from rescue.elements.library import LIBRARY, types_for_stage
from rescue.elements.schema import BUILTIN_TYPES, FLOOR_CHANGE
from rescue.elements.seeds import seed_types
from rescue.judge.perfect import MaximumScoreError, maximum_score
from rescue.maps import format as map_format
from rescue.maps.checks import RULES_TODO, check_line, check_maze
from rescue.maps.elements import LINE, MAZE
from rescue.maps.path_checks import maze_path_problems
from rescue.maps.taps import judge_taps
from rescue.maps.tile_library import connections, palette, stage_tiles
from rescue.rules.layout import model as layout_model
from rescue.rules.layout.check import MUST, NOTE, TODO
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant
from rescue.views.base import stage_url


class _Rules(NamedTuple):
    """The rule set a map is checked against with its layout in force and graph; all None: no rules."""

    rule_set: RescueRuleSet | None = None
    layout: dict | None = None
    graph: dict | None = None


def _stage_rules(stage) -> _Rules:
    """The rules of ``stage`` (None: the public builder), none for a stage whose rule set is missing
    or cannot score."""
    if stage is None:
        return _Rules()
    try:
        rule_set = rule_set_for(stage)
        if unusable_reason(rule_set.definition):
            return _Rules()
        return _Rules(rule_set, rule_set.effective_layout(), rule_set.definition)
    except NoRuleSet, layout_model.LayoutFormatError:
        return _Rules()


def _maximum(rule_set, document):
    if rule_set is None:
        return None
    try:
        found = maximum_score(rule_set, document)
    except MaximumScoreError:
        return None
    if found is None:
        return None
    return {"score": found["score"], "rule_set": rule_set.name, "breakdown": found["breakdown"]}


def _cards(document, stage, rules: _Rules) -> dict:
    """The cards of a map; ``stage`` None is the public builder (no rules: no taps, no maximum, no
    link to rules)."""
    rule_set, layout, graph = rules
    kind = document["league"]
    if kind == MAZE:
        problems = check_maze(document, layout, graph)
        problems += maze_path_problems(document, layout, graph=graph)
        problems.sort(key=lambda p: (MUST, TODO, NOTE).index(p.level))
    else:
        problems = check_line(document, layout, graph)
    taps = None
    if layout:
        entry = kind == LINE and wanted_variant(stage) == "entry"
        taps = judge_taps(document, layout, graph, kind, entry=entry)
    counts = {level: sum(p.level == level for p in problems) for level in (MUST, TODO, NOTE)}
    return {
        "taps": taps,
        "problems": problems,
        "maximum": _maximum(rule_set, document),
        "summary": f"Checks: {counts[MUST]} must fix, {counts[TODO]} to do, {counts[NOTE]} note{'' if counts[NOTE] == 1 else 's'}.",
        "rules_todo": RULES_TODO,
        "public": stage is None,
        "rules_url": "" if stage is None else stage_url("rescue:stage_rules", stage),
    }


def map_cards(stage, document) -> dict:
    """The cards of the map ``document`` of ``stage``; ``stage`` None: the public builder's, with the
    checks that need no rule set (walls, rings, the route), no taps and no maximum."""
    return _cards(document, stage, _stage_rules(stage))


def _library(stage, doc: dict) -> dict:
    """The element types a page offers for the map ``doc`` of ``stage``: ``defaults`` (what a fresh
    map starts with: the stage's own types) and ``library`` (every copy
    by group, every type the palette lists). A stage that has no type yet gets the site's
    seed types."""
    return _grouped(types_for_stage(stage)["library"], doc["league"])


def _grouped(groups: list[dict], league: str) -> dict:
    """``groups`` (``[{"group", "types"}]``) as a page's library; none at all: the bundled seed types."""
    if not groups:
        by_group: dict[str, list[dict]] = {}
        for t in seed_types(league).values():
            by_group.setdefault(t["group"], []).append(t)
        groups = [{"group": g, "types": list(ts)} for g, ts in by_group.items()]
    return {"defaults": [t for g in groups for t in g["types"]], "library": groups}


def palette_groups(document: dict, library: dict) -> list[str]:
    """The group names the palette lists, in the order it lists them: the map's own types first, then
    the library's that the map does not hold, each under its group or ``Built in`` (the floor change)
    or ``Other``. Mirrors ``groups()`` in ``static/js/rescue_editor_palette.js``. ``library`` is
    filtered by the map's league (Entry maps use their league's types), so a Maze map never offers a
    Line group."""
    have = {t["id"] for t in document["types"]}
    library_types = (t for g in library["library"] for t in g["types"] if t["id"] not in have)
    names = (
        t.get("group") or ("Built in" if t["id"] == FLOOR_CHANGE else "Other")
        for t in (*document["types"], *library_types)
    )
    return list(dict.fromkeys(names))


def _group_picker(document: dict, library: dict) -> dict:
    """The context of the palette's group pick list: its choices and, ticked by default, all of them."""
    names = palette_groups(document, library)
    return {"palette_group_choices": [(g, g) for g in names], "palette_groups": names}


def _fresh(doc: dict) -> bool:
    """Whether the map holds nothing but the built-in types and no element: a new map."""
    return not doc["elements"] and all(t["id"] in BUILTIN_TYPES for t in doc["types"])


def with_routes(doc: dict) -> dict:
    """The document for the page: a Line design also carries the ``routes`` the browser walks (the
    ways through the tile, worked out from its shapes); the server derives them again on every read."""
    if doc["league"] != LINE:
        return doc
    out = copy.deepcopy(doc)
    for design in out["tile_set"]["designs"].values():
        design["routes"] = connections.design_routes(connections.document_design(design))
    return out


def _inputs(layout, graph) -> dict:
    """``{input id: {"name", "fields": [{key, label, kind, options, source}]}}`` of the rule set's
    inputs: what the editor draws a linked type's map-side fields from (``source`` ``map``: the
    organizer sets it, ``computed``: worked out from the map, read only; fields the judge enters are
    left out)."""
    if layout is None or graph is None:
        return {}
    out = {}
    for node in graph["nodes"]:
        entry = layout["inputs"].get(node["id"])
        if not entry:
            continue
        fields = []
        for field in (node.get("settings") or {}).get("fields", []):
            how = (entry.get("fields") or {}).get(field["key"])
            source = {"map": "map", "map-computed": "computed"}.get(how)
            if source is None:
                continue
            fields.append(
                {
                    "key": field["key"],
                    "label": field.get("label") or field["key"],
                    "kind": field.get("kind", "text"),
                    "options": field.get("options", []),
                    "source": source,
                }
            )
        out[node["id"]] = {"name": str(node.get("label") or node["id"]), "fields": fields}
    return out


def _environment(document, rules: _Rules, library) -> dict:
    """What every builder page hands the browser: the types to place, the library the palette lists,
    whether a rule set is attached and the inputs it has."""
    rule_set, layout, graph = rules
    return {
        "league": document["league"],
        "types": library["defaults"],
        "library": library["library"],
        "inputs": _inputs(layout, graph),
        "ruleInputs": sorted(layout["inputs"]) if layout else None,
        "ruleSet": rule_set is not None,
        "ruleSetName": rule_set.name if rule_set else "",
    }


def _page_document(document: dict, library: dict) -> dict:
    """A new map opens with the tournament's types on its list."""
    if _fresh(document):
        document = copy.deepcopy(document)
        have = {t["id"] for t in document["types"]}
        document["types"] += [copy.deepcopy(t) for t in library["defaults"] if t["id"] not in have]
    return with_routes(document)


def _palette_entry(d: dict) -> dict:
    """A tile design as the browser's palette draws and places it."""
    return {
        **{k: d[k] for k in ("id", "name", "kind", "role", "shapes", "edges", "links")},
        "paths": d["paths"],
        "labels": d["labels"],
        "routes": connections.design_routes(connections.document_design(d)),
    }


def builder_context(stage, document, *, map_row, locked, user) -> dict:
    """Context of a stage's builder page for its map ``document``: the document and environment the
    browser draws from and the cards. A Line map adds the tile set: the stage's own tiles with a label
    filter that starts on the label the stage loaded them with, the notes of the links the rules have
    no input for and of tiles to relink, the link to the tile library for a site admin. The rules
    never pick a tile."""
    rules = _stage_rules(stage)
    cards = _cards(document, stage, rules)
    library = _library(stage, document)
    page = _page_document(document, library)
    environment = {
        **_environment(document, rules, library),
        "locked": locked,
        "draftKey": f"{stage.league.tournament_id}:{map_row.pk}",
    }
    tabs = stage_tiles.builder_tabs(stage, map_row, "map")
    context = {
        "kind": document["league"],
        "map_document": page,
        "builder_environment": environment,
        "cards": cards,
        **_group_picker(page, library),
        "builder_tabs": tabs,
    }
    if document["league"] == LINE:
        designs = palette.designs_for(document, stage)
        start = [label] if (label := stage_tiles.stage_label(stage)) else []
        inputs = rules.layout["inputs"] if rules.layout else None
        environment.update(_tile_environment(designs, start, palette.notes_for(designs, inputs)))
        context.update(
            _label_picker(designs, start),
            tiles_url=reverse("rescue_tiles:library") if user.is_superuser else "",
            tile_set_url=tabs[1]["url"],
        )
    return context


def _tile_environment(designs: list[dict], start: list[str], notes: dict) -> dict:
    """The tile palette of a Line builder's environment: the designs offered, the labels its filter
    starts on and the notes by design."""
    return {
        "tileLabels": start,
        "palette": {d["id"]: _palette_entry(d) for d in designs},
        "notes": notes,
    }


def _label_picker(designs: list[dict], start: list[str]) -> dict:
    """The context of the Map tab's label filter pick list: every label of the tiles offered, ticked
    on ``start``."""
    names = sorted({*start, *(label for d in designs for label in d["labels"])}, key=str.lower)
    return {"tile_label_choices": [(n, n) for n in names], "tile_labels": start}


def _public_library(league: str) -> dict:
    """The site library's types of ``league``, read only, as a page offers them."""
    groups: dict[str, list[dict]] = {}
    for row in LIBRARY.rows().filter(league=league):
        groups.setdefault(row.group, []).append(embed.embedded(row))
    return _grouped([{"group": g, "types": ts} for g, ts in groups.items()], league)


def public_builder_context(kind: str) -> dict:
    """Context of the public builder page of league ``kind`` (``/service/``): the Maze or Line
    builder's with no rule set, no tournament and nothing saved on the server. A fresh map starts
    with the site library's types; the types a visitor makes live in the map in the browser."""
    document = map_format.empty(kind, name="My map")
    library = _public_library(kind)
    page = _page_document(document, library)
    environment = {
        **_environment(document, _Rules(), library),
        "locked": False,
        "draftKey": f"public-{kind}",
        "public": True,
        "checkUrl": reverse("rescue_public:check"),
        "pngUrl": reverse("rescue_public:png"),
        "targetsUrl": reverse("rescue_public:targets_pdf"),
    }
    context = {
        "kind": kind,
        "map_document": page,
        "builder_environment": environment,
        "cards": map_cards(None, document),
        **_group_picker(page, library),
    }
    if kind == LINE:
        designs = palette.designs_for(document, None)
        if not any(d["library"] for d in designs):  # the site library was never loaded
            designs = [*palette.bundled_designs(), *designs]
        context.update(_label_picker(designs, []))
        environment.update(_tile_environment(designs, [], {}))
    return context
