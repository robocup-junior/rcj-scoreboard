"""The map builder's Elements side: the palette from the stage's rule set and the two cards (what
the judge taps on the map, the checks). The palette is the element types of the layout of the
stage's rule set, so a rule set that gains an input gains a placeable type with no code."""

from django.templatetags.static import static
from django.urls import reverse

from rescue.judge.perfect import MaximumScoreError, maximum_score
from rescue.maps.checks import RULES_TODO, check_line, check_maze
from rescue.maps.elements import LINE, MAZE
from rescue.maps.path_checks import maze_path_problems
from rescue.maps.taps import judge_taps
from rescue.maps.tile_library import palette
from rescue.rules.layout import model as layout_model
from rescue.rules.layout.check import MUST, NOTE, TODO
from rescue.rules.layout.element_types import types_in_force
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


def stage_types(stage) -> dict:
    """The element types in force for a stage's maps: its rule set's, plus the map-only standard
    ones; the standard set when it has no rule set (or none that can be read)."""
    _rule_set, layout, _graph, _why = _stage_rules(stage)
    return _types(stage, layout)


def _types(stage, layout) -> dict:
    return types_in_force(stage.stage_type, layout["element_types"] if layout else None)


def _cards(stage, taps, problems, maximum=None):
    counts = {level: sum(p.level == level for p in problems) for level in (MUST, TODO, NOTE)}
    return {
        "taps": taps,
        "problems": problems,
        "maximum": maximum,
        "summary": f"Checks: {counts[MUST]} must fix, {counts[TODO]} to do, {counts[NOTE]} note{'' if counts[NOTE] == 1 else 's'}.",
        "rules_todo": RULES_TODO,
        "rules_url": reverse(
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
    types = _types(stage, layout)
    problems = check_maze(document, types, layout, graph)
    problems += maze_path_problems(document, types, layout, graph=graph)
    problems.sort(key=lambda p: (MUST, TODO, NOTE).index(p.level))
    taps = judge_taps(document, layout, graph, MAZE) if layout else None
    return _cards(stage, taps, problems, _maximum(rule_set, document))


def _line_cards(stage, document, rule_set, layout, graph):
    taps = (
        judge_taps(document, layout, graph, LINE, entry=wanted_variant(stage) == "entry")
        if layout
        else None
    )
    problems = check_line(document, _types(stage, layout), layout, graph)
    return _cards(stage, taps, problems, _maximum(rule_set, document))


def map_cards(stage, document, kind) -> dict:
    """The cards of the map ``document`` of league ``kind``."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _maze_cards if kind == MAZE else _line_cards
    return cards(stage, document, rule_set, layout, graph)


def _environment(stage, kind, rule_set, layout, cards, locked) -> dict:
    """What every builder page hands the browser: the element types in force (the rule set's
    first), whether a rule set is attached, and where its rules are."""
    own = {t["id"] for t in layout["element_types"]} if layout else set()
    types = sorted(_types(stage, layout).values(), key=lambda t: t["id"] not in own)
    return {
        "league": kind,
        "types": types,
        "ruleSet": rule_set is not None,
        "ruleSetName": rule_set.name if rule_set else "",
        "locked": locked,
        "rulesUrl": cards["rules_url"],
    }


def maze_builder_context(stage, document, *, locked) -> dict:
    """Context of the Maze builder page for its map ``document``: the environment the browser draws
    its palette from and the cards."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _maze_cards(stage, document, rule_set, layout, graph)
    return {
        "map_document": document,
        "builder_environment": _environment(stage, MAZE, rule_set, layout, cards, locked),
        "cards": cards,
    }


def line_builder_context(stage, document, *, locked, user) -> dict:
    """Context of the Line builder page for its map ``document``: the Maze builder's environment
    plus the tile set (``tileSetMode`` ``tournament``: the designs the rule set is tagged on, the
    notes of the attributes it has no input for, the link to the tile library for a site admin)."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _line_cards(stage, document, rule_set, layout, graph)
    designs = palette.designs_for(document, rule_set)
    chosen = palette.chosen(document, rule_set)
    choices = [{"id": palette.ALL, "label": "All tiles usable"}]
    if rule_set is not None:
        choices.append({"id": palette.TAGGED, "label": f"Tagged for {rule_set.name}"})
    return {
        "map_document": document,
        "builder_environment": {
            **_environment(stage, LINE, rule_set, layout, cards, locked),
            "tileSetMode": "tournament",
            "tileSet": chosen,
            "tileSetChoices": choices,
            "designs": designs,
            "notes": palette.notes_for(designs, layout),
            "tileBase": static(palette.TILE_PICTURES),
            "tilesUrl": reverse("rescue_tiles:library") if user.is_superuser else "",
        },
        "cards": cards,
    }


def check_environment(stage, document) -> dict:
    """What the read-only grid of the course check page needs: the element types, and for a Line map
    the designs its file carries."""
    env = {"league": document["league"], "types": list(stage_types(stage).values()), "locked": True}
    if document["league"] == LINE:
        env["designs"] = [
            palette.from_document(k, v) for k, v in document["tile_set"]["designs"].items()
        ]
        env["tileBase"] = static(palette.TILE_PICTURES)
    return env
