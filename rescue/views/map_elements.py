"""The map builder's Elements side: the palette from the stage's rule set and the two cards (what
the judge taps on the map, the checks). The palette is the element types of the layout of the
stage's rule set, so a rule set that gains an input gains a placeable type with no code."""

from django.urls import reverse

from rescue.maps.checks import RULES_TODO, check_map, check_maze
from rescue.maps.elements import LINE, MAZE
from rescue.maps.taps import judge_taps
from rescue.rules.layout import model as layout_model
from rescue.rules.layout.check import MUST, NOTE, TODO
from rescue.rules.layout.element_types import in_palette, standard_types, types_in_force
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant

try:  # the Maze route checks and the perfect-run maximum land with the route work
    from rescue.judge.perfect import MaximumScoreError, maximum_score
    from rescue.maps.path_checks import maze_path_problems
except ImportError:
    maximum_score = maze_path_problems = None
    MaximumScoreError = ()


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


def _line_cards(stage, definition, layout, graph):
    taps = (
        judge_taps(definition, layout, graph, LINE, entry=wanted_variant(stage) == "entry")
        if layout
        else None
    )
    return _cards(stage, taps, check_map(definition, layout, graph))


def _maze_maximum(rule_set, document):
    if maximum_score is None or rule_set is None:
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
    if maze_path_problems is not None:
        problems += maze_path_problems(document, types, layout, graph=graph)
        problems.sort(key=lambda p: (MUST, TODO, NOTE).index(p.level))
    taps = judge_taps(document, layout, graph, MAZE) if layout else None
    return _cards(stage, taps, problems, _maze_maximum(rule_set, document))


def map_cards(stage, definition, kind) -> dict:
    """The cards of ``definition``: the map document for Maze, the editor definition for Line."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    if kind == MAZE:
        return _maze_cards(stage, definition, rule_set, layout, graph)
    return _line_cards(stage, definition, layout, graph)


def map_elements_context(stage, definition, kind) -> dict:
    """Template context of ``rescue/_map_elements.html`` for a Line editor ``definition``."""
    _rule_set, layout, graph, why = _stage_rules(stage)
    cards = _line_cards(stage, definition, layout, graph)
    # Without usable rules the palette is the standard set, linked to nothing (spec D47).
    types = layout["element_types"] if layout else list(standard_types(kind).values())
    return {
        "element_types": [t for t in types if in_palette(t) and t["store"]["kind"] != "start"],
        "element_types_why_not": why,
        "elements_kind": kind,
        "cards": cards,
        "rules_url": cards["rules_url"],
    }


def maze_builder_context(stage, document, *, locked) -> dict:
    """Context of the Maze builder page for its map ``document``: the environment the browser draws
    its palette from (every element type in force, the rule set's first) and the cards."""
    rule_set, layout, graph, _why = _stage_rules(stage)
    cards = _maze_cards(stage, document, rule_set, layout, graph)
    own = {t["id"] for t in layout["element_types"]} if layout else set()
    types = sorted(_types(stage, layout).values(), key=lambda t: t["id"] not in own)
    return {
        "map_document": document,
        "builder_environment": {
            "league": MAZE,
            "types": types,
            "ruleSet": rule_set is not None,
            "ruleSetName": rule_set.name if rule_set else "",
            "locked": locked,
            "rulesUrl": cards["rules_url"],
        },
        "cards": cards,
    }
