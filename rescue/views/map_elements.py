"""The map builder pages' side of the Python: the document and environment the browser editor draws
from, and the two cards (what the judge taps on the map, the checks). A map embeds its element types,
so the cards read the document alone; the types a page offers are the stage's own."""

import copy

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop, ngettext

from rescue.elements import embed
from rescue.elements.library import site_rows, types_for_stage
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
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant


def _stage_rules(stage):
    """``(rule_set, layout, graph, why)``: the stage's rule set with the layout in force and graph, or
    all three None and a plain sentence when it has none or cannot score."""
    try:
        rule_set = rule_set_for(stage)
    except NoRuleSet:
        return (
            None,
            None,
            None,
            "This stage has no rule set yet, so the element types are the standard ones.",
        )
    reason = unusable_reason(rule_set.definition)
    if reason:
        return (
            None,
            None,
            None,
            f"The rules of this stage can't score yet ({reason}), so the element types are the standard ones.",
        )
    try:
        layout = rule_set.effective_layout()
    except layout_model.LayoutFormatError:
        return (
            None,
            None,
            None,
            "The judge screen of this stage's rules can't be read, so the element types are the standard ones.",
        )
    return rule_set, layout, rule_set.definition, ""


def _cards(stage, taps, problems, maximum=None):
    """The cards of a map; ``stage`` None is the public builder (no rules: no taps, no maximum, no
    link to rules)."""
    counts = {level: sum(p.level == level for p in problems) for level in (MUST, TODO, NOTE)}
    return {
        "taps": taps,
        "problems": problems,
        "maximum": maximum,
        "summary": ngettext(
            "Checks: %(must)s must fix, %(todo)s to do, %(notes)s note.",
            "Checks: %(must)s must fix, %(todo)s to do, %(notes)s notes.",
            counts[NOTE],
        )
        % {"must": counts[MUST], "todo": counts[TODO], "notes": counts[NOTE]},
        "rules_todo": RULES_TODO,
        "public": stage is None,
        "rules_url": ""
        if stage is None
        else reverse(
            "rescue:stage_rules",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        ),
    }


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


def _maze_cards(stage, document, rule_set, layout, graph):
    problems = check_maze(document, layout, graph)
    problems += maze_path_problems(document, layout, graph=graph)
    problems.sort(key=lambda p: (MUST, TODO, NOTE).index(p.level))
    taps = judge_taps(document, layout, graph, MAZE) if layout else None
    return _cards(stage, taps, problems, _maximum(rule_set, document))


def _line_cards(stage, document, rule_set, layout, graph):
    taps = (
        judge_taps(document, layout, graph, LINE, entry=wanted_variant(stage) == "entry")
        if layout
        else None
    )
    problems = check_line(document, layout, graph)
    return _cards(stage, taps, problems, _maximum(rule_set, document))


def map_cards(stage, document, kind) -> dict:
    """The cards of the map ``document`` of league ``kind``."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _maze_cards if kind == MAZE else _line_cards
    return cards(stage, document, rule_set, layout, graph)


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


#: The groups this site names itself; every other group name is text of the type's author.
_BUILT_IN = gettext_noop("Built in")
_OTHER = gettext_noop("Other")


def palette_groups(document: dict, library: dict) -> list[str]:
    """The group names the palette lists, in the order it lists them: the map's own types first, then
    the library's that the map does not hold, each under its group or ``Built in`` (the floor change)
    or ``Other``. Mirrors ``groups()`` in ``static/js/rescue_editor_palette.js``. ``library`` is
    filtered by the map's league (Entry maps use their league's types), so a Maze map never offers a
    Line group."""
    have = {t["id"] for t in document["types"]}
    library_types = (t for g in library["library"] for t in g["types"] if t["id"] not in have)
    names = (
        t.get("group") or (_BUILT_IN if t["id"] == FLOOR_CHANGE else _OTHER)
        for t in (*document["types"], *library_types)
    )
    return list(dict.fromkeys(names))


def _group_picker(document: dict, library: dict) -> dict:
    """The context of the palette's group pick list: its choices and, ticked by default, all of them."""
    names = palette_groups(document, library)
    choices = [(name, _(name) if name in (_BUILT_IN, _OTHER) else name) for name in names]
    return {"palette_group_choices": choices, "palette_groups": names}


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


def _environment(stage, document, rule_set, layout, graph, cards, locked, library, map_row) -> dict:
    """What every builder page hands the browser: the types to place, the library the palette lists,
    whether a rule set is attached (and the inputs it has), and where its rules are."""
    return {
        "league": document["league"],
        "types": library["defaults"],
        "library": library["library"],
        "inputs": _inputs(layout, graph),
        "ruleInputs": sorted(layout["inputs"]) if layout else None,
        "ruleSet": rule_set is not None,
        "ruleSetName": rule_set.name if rule_set else "",
        "locked": locked,
        "rulesUrl": cards["rules_url"],
        "draftKey": f"{stage.league.tournament_id}:{map_row.pk}",
    }


def _page_document(document: dict, library: dict) -> dict:
    """A new map opens with the tournament's types on its list."""
    if _fresh(document):
        document = copy.deepcopy(document)
        have = {t["id"] for t in document["types"]}
        document["types"] += [copy.deepcopy(t) for t in library["defaults"] if t["id"] not in have]
    return with_routes(document)


def maze_builder_context(stage, document, *, map_row, locked) -> dict:
    """Context of the Maze builder page for its map ``document``: the document and environment the
    browser draws from and the cards."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _maze_cards(stage, document, rule_set, layout, graph)
    library = _library(stage, document)
    page = _page_document(document, library)
    return {
        "kind": MAZE,
        "map_document": page,
        "builder_environment": _environment(
            stage, document, rule_set, layout, graph, cards, locked, library, map_row
        ),
        "cards": cards,
        **_group_picker(page, library),
        "builder_tabs": stage_tiles.builder_tabs(stage, map_row, "map"),
    }


def _palette_entry(d: dict) -> dict:
    """A tile design as the browser's palette draws and places it."""
    return {
        **{k: d[k] for k in ("id", "name", "kind", "role", "shapes", "edges", "links")},
        "paths": d["paths"],
        "labels": d["labels"],
        "routes": connections.design_routes(connections.document_design(d)),
    }


def line_builder_context(stage, document, *, map_row, locked, user) -> dict:
    """Context of the Line builder page for its map ``document``: the Maze builder's, plus the tile
    set (the stage's own tiles with a label filter that starts on the label the stage loaded them
    with, the notes of the links the rules have no input for and of tiles to relink, the link to
    the tile library for a site admin). The rules never pick a tile."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _line_cards(stage, document, rule_set, layout, graph)
    library = _library(stage, document)
    page = _page_document(document, library)
    designs = palette.designs_for(document, stage)
    start = [label] if (label := stage_tiles.stage_label(stage)) else []
    by_id = {d["id"]: _palette_entry(d) for d in designs}
    environment = _environment(
        stage, document, rule_set, layout, graph, cards, locked, library, map_row
    )
    environment.update(
        {
            "tileLabels": start,
            "palette": by_id,
            "notes": palette.notes_for(designs, layout),
        }
    )
    return {
        "kind": LINE,
        "map_document": page,
        "builder_environment": environment,
        "cards": cards,
        **_group_picker(page, library),
        **_label_picker(designs, start),
        "tiles_url": reverse("rescue_tiles:library") if user.is_superuser else "",
        "builder_tabs": (tabs := stage_tiles.builder_tabs(stage, map_row, "map")),
        "tile_set_url": tabs[1]["url"],
    }


def _label_picker(designs: list[dict], start: list[str]) -> dict:
    """The context of the Map tab's label filter pick list: every label of the tiles offered, ticked
    on ``start``."""
    names = sorted({*start, *(label for d in designs for label in d["labels"])}, key=str.lower)
    return {"tile_label_choices": [(n, n) for n in names], "tile_labels": start}


def _public_library(league: str) -> dict:
    """The site library's types of ``league``, read only, as a page offers them."""
    groups: dict[str, list[dict]] = {}
    for row in site_rows(league):
        groups.setdefault(row.group, []).append(embed.embedded(row))
    return _grouped([{"group": g, "types": ts} for g, ts in groups.items()], league)


def public_cards(document: dict) -> dict:
    """The cards of ``document`` with no rule set: the checks that need none (walls, rings, the
    route), no taps and no maximum."""
    cards = _maze_cards if document["league"] == MAZE else _line_cards
    return cards(None, document, None, None, None)


def public_builder_context(kind: str) -> dict:
    """Context of the public builder page of league ``kind`` (``/service/``): the Maze or Line
    builder's with no rule set, no tournament and nothing saved on the server. A fresh map starts
    with the site library's types; the types a visitor makes live in the map in the browser."""
    document = map_format.empty(kind, name="My map")
    library = _public_library(kind)
    page = _page_document(document, library)
    environment = {
        "league": kind,
        "types": library["defaults"],
        "library": library["library"],
        "inputs": {},
        "ruleInputs": None,
        "ruleSet": False,
        "ruleSetName": "",
        "locked": False,
        "rulesUrl": "",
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
        "cards": public_cards(document),
        **_group_picker(page, library),
    }
    if kind == LINE:
        designs = palette.designs_for(document, None)
        if not any(d["library"] for d in designs):  # the site library was never loaded
            designs = [*palette.bundled_designs(), *designs]
        context.update(_label_picker(designs, []))
        environment.update(
            {
                "tileLabels": [],
                "palette": {d["id"]: _palette_entry(d) for d in designs},
                "notes": {},
            }
        )
    return context


def check_environment(document) -> dict:
    """What the read-only grid of the course check page needs."""
    return {"league": document["league"]}
