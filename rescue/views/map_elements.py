"""The map builder's Elements side: the palette from the stage's rule set and the two cards (what
the judge taps on the map, the checks). The palette is the element types of the layout of the
stage's rule set, so a rule set that gains an input gains a placeable type with no code."""

from django.urls import reverse

from rescue.maps.checks import RULES_TODO, check_map
from rescue.maps.taps import judge_taps
from rescue.rules.layout import model as layout_model
from rescue.rules.layout.check import MUST, NOTE, TODO
from rescue.rules.layout.element_types import in_palette, standard_types, types_in_force
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant


def _stage_rules(stage):
    """``(layout, graph, why)``: the layout in force and graph of the stage's rule set, or both None
    and a plain sentence when it has none or cannot score."""
    try:
        rule_set = rule_set_for(stage)
    except NoRuleSet:
        return (
            None,
            None,
            "This stage has no rule set yet, so the element types are the standard ones.",
        )
    reason = unusable_reason(rule_set.definition)
    if reason:
        return (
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
            "The judge screen of this stage's rules can't be read, so the element types are the standard ones.",
        )
    return layout, rule_set.definition, ""


def stage_types(stage) -> dict:
    """The element types in force for a stage's maps: its rule set's, plus the map-only standard
    ones; the standard set when it has no rule set (or none that can be read)."""
    layout, _graph, _why = _stage_rules(stage)
    league = stage.stage_type
    return types_in_force(league, layout["element_types"] if layout else None)


def _cards(stage, definition, kind, layout, graph):
    taps = (
        judge_taps(definition, layout, graph, kind, entry=wanted_variant(stage) == "entry")
        if layout
        else None
    )
    problems = check_map(definition, layout, graph, kind)
    counts = {level: sum(p.level == level for p in problems) for level in (MUST, TODO, NOTE)}
    return {
        "taps": taps,
        "problems": problems,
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


def map_cards(stage, definition, kind) -> dict:
    layout, graph, _why = _stage_rules(stage)
    return _cards(stage, definition, kind, layout, graph)


def map_elements_context(stage, definition, kind) -> dict:
    """Template context of ``rescue/_map_elements.html`` for a normalized ``definition``."""
    layout, graph, why = _stage_rules(stage)
    cards = _cards(stage, definition, kind, layout, graph)
    # Without usable rules the palette is the standard set, linked to nothing (spec D47).
    types = layout["element_types"] if layout else list(standard_types(kind).values())
    return {
        "element_types": [t for t in types if in_palette(t) and t["store"]["kind"] != "start"],
        "element_types_why_not": why,
        "elements_kind": kind,
        "cards": cards,
        "rules_url": cards["rules_url"],
    }
