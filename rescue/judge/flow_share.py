"""A score rule is shared: every stage on a rule set scores with the same ``score_rules``, so editing
one in a stage's designer changes it for all of them (spec D108).

A rule's identity is the score action it came from: ``<flow key>.<act node id>`` (a field of a stretch
list makes one rule per list, ``<flow key>.<node id>.<input>``). The template's ids are the same in every
stage copy, so the stage copies of one template name the same rules. When stage A saves:

* each score action in A's draft **replaces** the rule set's rule with that identity (an identity the
  rule set lacks is added), and is **written through** to every other stage's stored screen: the node's
  fields and, when they differ, the conditions that feed it, so that screen still compiles to the
  rule set's rule;
* a score action A's stored screen had and the draft lacks is **deleted**: its rule goes from the
  rule set, and the node (and what fed only it) from every other stage's screen;
* a rule whose action no stage's screen has any more is dropped; a rule no screen could have made
  (one of the starter's, or older than the flows) stays, unless a score action of A makes the same
  rule, which takes its place.

Other stages that have never opened their screen, or hold one older than version 3, are brought to
version 3 first (their flows from the questions' rules as they were before this save). :func:`plan`
works it all out without writing; :func:`apply` writes it.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from rescue.judge import flow_checks, flows, screen
from rescue.judge.models import RescueJudgeScreen
from rescue.rules.models import RescueStageRules
from rescue.rules.service import NoRuleSet

STEP_Y = 110  # where a node added to another stage's flow goes: this far below its lowest node


def score_acts(layout: dict) -> dict[tuple[str, str], dict]:
    """``{(flow key, node id): node}`` of the score actions of a read screen."""
    return {
        (key, n["id"]): n
        for key, flow in layout["flows"].items()
        for n in flow["nodes"]
        if n["type"] == "act" and n["do"] in flows.SCORE_ACTS
    }


def owns(rule_id: str, key: str, node_id: str) -> bool:
    """Whether the rule ``rule_id`` came from the action ``node_id`` of flow ``key``."""
    base = f"{key}.{node_id}"
    return rule_id == base or rule_id.startswith(base + ".")


def parse_id(rule_id: str, keys: set[str]) -> tuple[str, str] | None:
    """``(flow key, node id)`` a rule id names, by the longest flow key it starts with; None for an
    id no flow could have made."""
    for key in sorted(keys, key=len, reverse=True):
        if rule_id.startswith(key + "."):
            return key, rule_id[len(key) + 1 :].split(".")[0]
    return None


def bare(rule: dict) -> dict:
    return {k: v for k, v in rule.items() if k != "id"}


# --- the graph of one action ---------------------------------------------------------------------


def ancestors(flow: dict, node_id: str) -> set[str]:
    """The nodes that feed ``node_id``, directly or not."""
    ix = flows.in_index(flow)
    found: set[str] = set()
    todo = [node_id]
    while todo:
        for n in flows.ins(flow, todo.pop(), ix):
            if n["id"] not in found:
                found.add(n["id"])
                todo.append(n["id"])
    return found - {node_id}


def _shape(flow: dict, node_id: str) -> tuple:
    """What an action is made of, for comparing: its node and the nodes and links that feed it, by
    id, without positions."""
    ids = ancestors(flow, node_id) | {node_id}
    nodes = {
        n["id"]: {k: v for k, v in n.items() if k not in ("x", "y")}
        for n in flow["nodes"]
        if n["id"] in ids
    }
    links = sorted(
        (k["from"], k["to"]) for k in flow["links"] if k["to"] in ids and k["from"] in ids
    )
    return (sorted(nodes.items()), links)


def same_action(a: dict, b: dict, node_id: str) -> bool:
    return _shape(a, node_id) == _shape(b, node_id)


def copy_action(src: dict, dst: dict, node_id: str) -> None:
    """Make the action ``node_id`` of flow ``dst`` what it is in ``src``: its fields, and the nodes and
    links that feed it, by id (positions kept where ``dst`` has the node). What fed it in ``dst`` and no
    longer does, and feeds nothing else, goes."""
    ids = ancestors(src, node_id) | {node_id}
    before = ancestors(dst, node_id)
    lowest = max((n["y"] for n in dst["nodes"]), default=-STEP_Y)
    top = min(n["y"] for n in src["nodes"] if n["id"] in ids)
    mine = {n["id"]: n for n in dst["nodes"]}
    for n in src["nodes"]:
        if n["id"] not in ids:
            continue
        if n["id"] in mine:
            kept = {"x": mine[n["id"]]["x"], "y": mine[n["id"]]["y"]}
            mine[n["id"]].clear()
            mine[n["id"]].update({**copy.deepcopy(n), **kept})
        else:
            dst["nodes"].append({**copy.deepcopy(n), "y": n["y"] - top + lowest + STEP_Y})
    dst["links"] = [k for k in dst["links"] if k["to"] not in ids] + [
        dict(k) for k in src["links"] if k["to"] in ids and k["from"] in ids
    ]
    _prune(dst, before - ids)


def _prune(flow: dict, candidates: set[str]) -> None:
    """Remove the ``candidates`` that feed nothing now (and so on for what they alone fed)."""
    gone: set[str] = set()
    again = True
    while again:
        again = False
        for ident in candidates - gone:
            outs = [k["to"] for k in flow["links"] if k["from"] == ident and k["to"] not in gone]
            if not outs:
                gone.add(ident)
                again = True
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] not in gone]
    flow["links"] = [k for k in flow["links"] if k["from"] not in gone and k["to"] not in gone]


def remove_action(flow: dict, node_id: str) -> None:
    """Remove the action and the nodes that fed only it."""
    above = ancestors(flow, node_id)
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != node_id]
    flow["links"] = [k for k in flow["links"] if node_id not in (k["from"], k["to"])]
    _prune(flow, above)


# --- the plan ----------------------------------------------------------------------------------


@dataclass
class Sibling:
    stage: object
    row: RescueJudgeScreen  # stored, or not yet (a stage that never opened its screen)
    layout: dict
    changed: bool  # to be written: edited, upgraded to version 3 or made from its template


@dataclass
class Plan:
    rules: list[dict]
    siblings: list[Sibling] = field(default_factory=list)


def _siblings(stage, rule_set, controls: dict) -> list[Sibling]:
    found = []
    links = RescueStageRules.objects.filter(rule_set=rule_set).exclude(stage=stage)
    for link in sorted(links.select_related("stage"), key=lambda link: link.stage_id):
        row = RescueJudgeScreen.objects.filter(stage=link.stage).first()
        try:
            targets = screen.targets_for(link.stage)
            targets.controls = controls
            fresh = row is None
            if fresh:
                row = screen.new_for(link.stage)
            old = row.layout.get("version") if isinstance(row.layout, dict) else None
            found.append(
                Sibling(
                    link.stage,
                    row,
                    screen.link(row.layout, targets),
                    fresh or old != screen.VERSION,
                )
            )
        except screen.ScreenFormatError, NoRuleSet:
            continue  # a screen this site cannot read stays as it is
    return found


def plan(
    stage,
    rule_set,
    old: dict | None,
    new: dict,
    mine: list[dict],
    controls: dict,
    old_rules: list[dict] | None = None,
) -> Plan:
    """What saving ``new`` (a read screen, linked) as ``stage``'s makes of the rule set's score rules
    and of the other stages' screens. ``old``: the screen ``stage`` has stored (None: none);
    ``mine``: the rules ``new``'s flows compile to; ``old_rules``: what the stored ``old`` compiles to
    (rules of the rule set no flow has made yet, the starter's, that it makes are its from now on); ``controls``: the rule set's questions as they are
    now (a screen older than version 3 gets its flows from their rules)."""
    siblings = _siblings(stage, rule_set, controls)
    rules = [dict(r) for r in rule_set.effective_layout().get("score_rules") or []]
    now, was = score_acts(new), score_acts(old) if old else {}
    keys = {k for k in new["flows"]} | {k for s in siblings for k in s.layout["flows"]}
    for known in (
        old_rules or []
    ):  # the starter's rule an action of the stored screen makes: keyed now
        at = next(
            (
                i
                for i, r in enumerate(rules)
                if parse_id(r["id"], keys) is None and bare(r) == bare(known)
            ),
            None,
        )
        if at is not None:
            rules[at] = {**rules[at], "id": known["id"]}
    made: dict[tuple[str, str], list[dict]] = {}
    for rule in mine:
        where = flow_checks._where(new, rule["id"])
        if where:
            made.setdefault(where, []).append(rule)
    for ident in now:
        key, node_id = ident
        new_rules = made.get(ident, [])
        contents = [bare(r) for r in new_rules]
        # a rule no flow made (the starter's) that the action makes too is the action's now
        rules = [r for r in rules if not (parse_id(r["id"], keys) is None and bare(r) in contents)]
        at = next((i for i, r in enumerate(rules) if owns(r["id"], key, node_id)), len(rules))
        rules = [r for r in rules if not owns(r["id"], key, node_id)]
        rules[at:at] = [dict(r) for r in new_rules]
        for sib in siblings:
            flow = sib.layout["flows"].get(key)
            if flow is None:
                continue
            if any(n["id"] == node_id for n in flow["nodes"]) and same_action(
                new["flows"][key], flow, node_id
            ):
                continue
            copy_action(new["flows"][key], flow, node_id)
            sib.changed = True
    for key, node_id in was.keys() - now.keys():  # deleted in this stage's draft: gone for all
        rules = [r for r in rules if not owns(r["id"], key, node_id)]
        for sib in siblings:
            flow = sib.layout["flows"].get(key)
            if flow and any(n["id"] == node_id for n in flow["nodes"]):
                remove_action(flow, node_id)
                sib.changed = True
    held = set(now) | {i for s in siblings for i in score_acts(s.layout)}
    rules = [r for r in rules if (where := parse_id(r["id"], keys)) is None or where in held]
    return Plan(rules, siblings)


def apply(result: Plan) -> None:
    """Write the other stages' screens the plan changed."""
    for sib in result.siblings:
        if not sib.changed:
            continue
        sib.row.layout = sib.layout
        sib.row.save()
