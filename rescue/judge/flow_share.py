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
  rule, which takes its place;
* a score action A did not change but whose rule is not in force (the rule set was switched or
  updated from the library) is written too, unless another stage's stored screen agrees with the
  rules in force (:func:`off_rules`); a screen that lacks the action agrees when no rule in force
  does what it does.

Other stages that have never opened their screen, or hold one older than version 3, are brought to
version 3 first (their flows from the questions' rules as they were before this save). :func:`plan`
works it all out without writing; :func:`apply` writes it.
"""

from __future__ import annotations

import contextlib
import copy
from dataclasses import dataclass, field

from rescue.judge import flow_checks, flow_rules, flows, screen
from rescue.judge.flow_graph import is_score
from rescue.judge.models import RescueJudgeScreen
from rescue.rules.layout import score_rules
from rescue.rules.models import RescueStageRules
from rescue.rules.service import NoRuleSet

STEP_Y = 110  # where a node added to another stage's flow goes: this far below its lowest node


def score_acts(layout: dict) -> dict[tuple[str, str], dict]:
    """``{(flow key, node id): node}`` of the score actions of a read screen."""
    return {
        (key, n["id"]): n
        for key, flow in layout["flows"].items()
        for n in flow["nodes"]
        if is_score(n)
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
    targets: screen.Targets


@dataclass
class Plan:
    rules: list[dict]
    siblings: list[Sibling] = field(default_factory=list)


class SiblingCannot(Exception):
    """Another stage cannot take a shared score change: saving it would leave that stage's screen and
    the rule set saying different things. ``message`` names the stage and what it lacks; ``key`` and
    ``node_id`` are the action."""

    def __init__(self, message: str, key: str, node_id: str):
        super().__init__(message)
        self.message, self.key, self.node_id = message, key, node_id


class TooManyRules(Exception):
    """The rule set would hold more score rules than it may; ``count`` is how many."""

    def __init__(self, count: int):
        super().__init__(count)
        self.count = count


def bare_rules(rules) -> list[dict]:
    """Score rules without their ids (a rule's name is no part of what it scores)."""
    return [bare(r) for r in rules or []]


def _label(stage) -> str:
    return f"{stage.league.abbrev} · {stage.name}"


def lock_screens(rule_set) -> None:
    """Lock the stored screens of every stage on ``rule_set``, in the order of their stage ids (the
    caller holds the rule set's own lock first): two saves of stages that share it wait for each other
    instead of writing over each other."""
    list(
        RescueJudgeScreen.objects.select_for_update()
        .filter(stage__in=RescueStageRules.objects.filter(rule_set=rule_set).values("stage"))
        .order_by("stage_id")
    )


def _siblings(stage, rule_set, controls: dict) -> list[Sibling]:
    found = []
    links = RescueStageRules.objects.filter(rule_set=rule_set).exclude(stage=stage)
    for link in sorted(links.select_related("stage__league"), key=lambda link: link.stage_id):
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
                    targets,
                )
            )
        except screen.ScreenFormatError, NoRuleSet:
            continue  # a screen this site cannot read stays as it is
    return found


# --- writing an action through to another screen ----------------------------------------------


def _needed_blocks(flow: dict, node_id: str) -> list[str]:
    """The blocks the action reads (the answer sources that feed it) or changes (its target)."""
    ids = ancestors(flow, node_id) | {node_id}
    found = [
        n["block"]
        for n in flow["nodes"]
        if n["id"] in ids and n["type"] == "src" and n["key"] == "answer" and n.get("block")
    ]
    act = next(n for n in flow["nodes"] if n["id"] == node_id)
    if (act.get("tgt") or "")[:2] == "b:":
        found.append(act["tgt"][2:])
    return found


def transfer(
    src: dict, dst: dict, key: str, node_id: str, *, can_remove: bool = True
) -> tuple[dict | None, str]:
    """``dst`` (a read screen) with the action ``node_id`` of flow ``key`` made what it is in ``src``,
    or ``(None, why not and what to do)``. A block the action reads or changes is the block of ``dst``
    with the same id: a template's blocks have one id on every stage and a block or group made on a
    stage has a random one (``blk_…``, ``grp_…``), so the same id is the same block, never a guess
    from its label. One ``dst`` lacks is copied when it is a plain Yes/No question (a control's),
    into the group it is in when ``dst`` has that group; any other block missing, or a result the
    reader refuses, leaves ``dst`` as it is. ``dst`` must have the flow ``key``. ``can_remove``: the
    person can remove the action to get out of it (a template's cannot)."""
    out = copy.deepcopy(dst)
    sblocks = {b["id"]: b for b in src["blocks"]}
    for block_id in _needed_blocks(src["flows"][key], node_id):
        block = sblocks.get(block_id)
        mine = next((b for b in out["blocks"] if b["id"] == block_id), None)
        if mine:
            if (
                block and block["kind"] != mine["kind"]
            ):  # an old stage's counter id (blk1) can be anything
                add = f"Add the block to that stage first{', or remove the action' if can_remove else ''}."
                return None, f"its block of that id is not “{block['label']}”. {add}"
            continue
        if not block or block["kind"] != "yesno" or "control" not in (block["link"] or {}):
            how = "use a block that both stages have from the template"
            add = f"Only a template's block or a Yes/No question is shared between stages (a block of the same name made on that stage is another block): {how}{', or remove the action' if can_remove else ''}."
            return None, f"it has no block “{(block or {}).get('label') or block_id}”. {add}"
        out["blocks"].append({**copy.deepcopy(block), "origin": "stage"})
        for g in src["groups"]:
            if block_id in g["members"]:
                for mine in out["groups"]:
                    if mine["id"] == g["id"]:
                        mine["members"].append(block_id)
    copy_action(src["flows"][key], out["flows"][key], node_id)
    try:
        return screen.read(out), ""
    except screen.ScreenFormatError as error:
        fix = "Fix it first, or remove the action." if can_remove else "Fix it on that stage first."
        return None, f"its screen would not be readable with it ({error}). {fix}"


def adopt_shared(stage, row, targets: screen.Targets) -> None:
    """Make the screen ``row`` of ``stage``, just made from its library template, say what the other
    stages on its rule set say about the score actions they share: the rule set holds the shared
    values, not the template's, and drop those they deleted. ``row.layout`` is changed; nothing is
    stored."""
    link = RescueStageRules.objects.filter(stage=stage).first()
    if link is None:
        return
    others = RescueJudgeScreen.objects.filter(
        stage__in=RescueStageRules.objects.filter(rule_set=link.rule_set_id)
        .exclude(stage=stage)
        .values("stage")
    ).order_by("stage_id")
    layout = row.layout
    shared, lacked = set(), set()
    for other in others:
        if not isinstance(other.layout, dict) or other.layout.get("version") != screen.VERSION:
            continue
        for (key, node_id), _node in score_acts(layout).items():
            flow = other.layout["flows"].get(key)
            mine = layout["flows"].get(key)
            if not flow:
                continue
            if not any(n["id"] == node_id for n in flow["nodes"]):
                lacked.add((key, node_id))
                continue
            shared.add((key, node_id))
            if any(n["id"] == node_id for n in mine["nodes"]) and same_action(flow, mine, node_id):
                continue
            changed, _why = transfer(screen.read(other.layout), layout, key, node_id)
            if changed:
                layout = changed
    row.layout = _drop_deleted(layout, lacked - shared, targets, link.rule_set)


def _drop_deleted(layout: dict, lacked: set, targets: screen.Targets, rule_set) -> dict:
    """``layout`` without the ``lacked`` actions (another stage's screen has the flow, none has the
    action) that no rule in force does: they were deleted."""
    if not lacked:
        return layout
    linked = screen.link(layout, targets)
    try:
        made = rules_by_action(linked, flow_rules.compile(linked, targets))
    except flow_rules.FlowError:
        return layout
    held = bare_rules(rule_set.effective_layout().get("score_rules"))
    for key, node_id in lacked:
        if (key, node_id) not in made or not _slots_free(made[key, node_id], held):
            continue
        candidate = copy.deepcopy(layout)
        remove_action(candidate["flows"][key], node_id)
        # unreadable without it: keep it, the designer says it is not in force
        with contextlib.suppress(screen.ScreenFormatError):
            layout = screen.read(candidate)
    return layout


def rules_by_action(layout: dict, rules: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """The compiled ``rules`` of ``layout`` by the ``(flow key, node id)`` that made them."""
    made: dict[tuple[str, str], list[dict]] = {}
    for rule in rules:
        if where := flow_checks._where(layout, rule["id"]):
            made.setdefault(where, []).append(rule)
    return made


def _slots_free(rules: list[dict], held: list[dict]) -> bool:
    """Whether no rule in force (``held``) does what any of ``rules`` does, at any number."""
    taken = [slot(r) for r in held]
    return not any(slot(r) in taken for r in rules)


def _agrees(sib: Sibling, ident: tuple[str, str], held: list[dict], rules: list[dict]) -> bool:
    """Whether the stored screen of ``sib`` says about the action ``ident`` (which makes ``rules``)
    what the rules in force do: it holds it as they do, or lacks it and they do too."""
    if sib.row.pk is None:
        return False
    if ident not in score_acts(sib.layout):
        return ident[0] in sib.layout["flows"] and _slots_free(rules, held)
    try:
        theirs = rules_by_action(sib.layout, flow_rules.compile(sib.layout, sib.targets))
    except flow_rules.FlowError:
        return False
    return ident in theirs and all(bare(r) in held for r in theirs[ident])


def off_rules(
    old: dict | None, new: dict, mine: list[dict], held: list[dict], siblings
) -> dict[tuple[str, str], str]:
    """The score actions ``new`` has as the stored screen ``old`` had them, but whose rules
    (``mine``) are not among the rules in force (``held``, without ids): the rule set was switched
    or updated under the screen. Each maps to the other stage whose screen agrees with the rules in
    force (a Save keeps them), or ``""`` (a Save writes this screen's action). ``siblings``: called
    for the other stages, only when an action is off."""
    if not old:
        return {}
    was = score_acts(old)
    made = rules_by_action(new, mine)
    off = [
        ident
        for ident, rules in made.items()
        if ident in was
        and same_action(new["flows"][ident[0]], old["flows"][ident[0]], ident[1])
        and any(bare(r) not in held for r in rules)
    ]
    others = siblings() if off else []
    return {
        ident: next((_label(s.stage) for s in others if _agrees(s, ident, held, made[ident])), "")
        for ident in off
    }


def slot(rule: dict) -> dict:
    """What a rule does without its name and its number: two rules of one slot differ in how much."""
    return {k: v for k, v in rule.items() if k not in ("id", "n", "value")}


def owned_by_others(stage, rule_set, controls: dict) -> set[tuple[str, str]]:
    """The ``(flow key, node id)`` of the score actions the stored screens of the other stages hold."""
    found = set()
    for sib in _siblings(stage, rule_set, controls):
        found |= set(score_acts(sib.layout))
    return found


# --- the plan ----------------------------------------------------------------------------------


def plan(
    stage,
    rule_set,
    old: dict | None,
    new: dict,
    mine: list[dict],
    controls: dict,
    old_rules: list[dict] | None = None,
    *,
    can_remove: bool = True,
) -> Plan:
    """What saving ``new`` (a read screen, linked) as ``stage``'s makes of the rule set's score rules
    and of the other stages' screens; only the score actions this save changed (against ``old``, the
    screen ``stage`` has stored) count, so a stage that joined late never puts its template's values
    back. ``mine``: the rules ``new``'s flows compile to; ``old_rules``: what ``old`` compiles to (rules
    of the rule set no flow has made yet, the starter's, that it makes are its from now on);
    ``controls``: the rule set's questions as they are now (a screen older than version 3 gets its
    flows from their rules). Raises :class:`TooManyRules`, and :class:`SiblingCannot` when another stage cannot take a change
    (``can_remove``: see :func:`transfer`)."""
    if len(mine) > score_rules.MAX_RULES:
        raise TooManyRules(len(mine))
    siblings = _siblings(stage, rule_set, controls)
    now, was = score_acts(new), score_acts(old) if old else {}
    keys = sorted(
        set(new["flows"]) | {k for s in siblings for k in s.layout["flows"]}, key=len, reverse=True
    )
    # every rule with the action it names, worked out once
    entries = [
        [dict(r), parse_id(r["id"], keys)]
        for r in rule_set.effective_layout().get("score_rules") or []
    ]
    for known in (
        old_rules or []
    ):  # the starter's rule an action of the stored screen makes: keyed now
        at = next(
            (i for i, (r, where) in enumerate(entries) if where is None and bare(r) == bare(known)),
            None,
        )
        if at is not None:
            entries[at] = [{**entries[at][0], "id": known["id"]}, parse_id(known["id"], keys)]
    made = rules_by_action(new, mine)
    held_now = bare_rules(rule_set.effective_layout().get("score_rules"))
    off = off_rules(old, new, mine, held_now, lambda: siblings)
    made_before = rules_by_action(old, old_rules or []) if old else {}
    for ident in now:
        key, node_id = ident
        if (
            old is not None
            and ident in was
            and same_action(new["flows"][key], old["flows"][key], node_id)
            and off.get(ident) != ""
        ):
            continue  # not changed by this save: the rule set's value stands
        new_rules = made.get(ident, [])
        contents = [bare(r) for r in new_rules]
        # a rule no flow made (the starter's) that the action makes too is the action's now
        entries = [e for e in entries if not (e[1] is None and bare(e[0]) in contents)]
        # nor one that differs only in its number, when the stored screen's rule was not in force
        # (the rules were reset under it): it would still count
        before = made_before.get(ident, [])
        if off.get(ident) == "" or any(bare(r) not in held_now for r in before):
            slots = [slot(r) for r in (*new_rules, *before)]
            entries = [e for e in entries if not (e[1] is None and slot(e[0]) in slots)]
        at = next(
            (i for i, (r, _w) in enumerate(entries) if owns(r["id"], key, node_id)), len(entries)
        )
        entries = [e for e in entries if not owns(e[0]["id"], key, node_id)]
        entries[at:at] = [[dict(r), ident] for r in new_rules]
        if len(entries) > score_rules.MAX_RULES:
            raise TooManyRules(len(entries))
        for sib in siblings:
            flow = sib.layout["flows"].get(key)
            if flow is None or (  # a group this stage lacks: the action is the other stage's own
                any(n["id"] == node_id for n in flow["nodes"])
                and same_action(new["flows"][key], flow, node_id)
            ):
                continue
            changed, why = transfer(new, sib.layout, key, node_id, can_remove=can_remove)
            if changed is None:
                raise SiblingCannot(
                    f"Stage “{_label(sib.stage)}” cannot take this score action: {why}",
                    key,
                    node_id,
                )
            sib.layout, sib.changed = changed, True
    for key, node_id in was.keys() - now.keys():  # deleted in this stage's draft: gone for all
        # and the rule no flow made in its place (the rules were reset under it)
        before = made_before.get((key, node_id), [])
        reset = any(bare(r) not in held_now for r in before)
        slots = [slot(r) for r in before] if reset else []
        entries = [
            e
            for e in entries
            if not (owns(e[0]["id"], key, node_id) or (e[1] is None and slot(e[0]) in slots))
        ]
        for sib in siblings:
            flow = sib.layout["flows"].get(key)
            if flow and any(n["id"] == node_id for n in flow["nodes"]):
                candidate = copy.deepcopy(sib.layout)
                remove_action(candidate["flows"][key], node_id)
                try:
                    sib.layout, sib.changed = screen.read(candidate), True
                except screen.ScreenFormatError as error:
                    raise SiblingCannot(
                        f"Stage “{_label(sib.stage)}” cannot lose this score action: its screen "
                        f"would not be readable without it ({error}). Fix it first.",
                        key,
                        node_id,
                    ) from error
    held = set(now) | {i for s in siblings for i in score_acts(s.layout)}
    rules = [r for r, where in entries if where is None or where in held]
    if len(rules) > score_rules.MAX_RULES:
        raise TooManyRules(len(rules))
    return Plan(rules, siblings)


def apply(result: Plan) -> None:
    """Write the other stages' screens the plan changed (the caller holds the locks)."""
    for sib in result.siblings:
        if not sib.changed:
            continue
        if sib.row.pk is None:  # never opened: made now, unless another request just made it
            row, made = RescueJudgeScreen.objects.get_or_create(
                stage=sib.stage,
                defaults={
                    "layout": sib.layout,
                    "template": sib.row.template,
                    "template_hash": sib.row.template_hash,
                },
            )
            if made:
                continue
            sib.row = row
        sib.row.layout = sib.layout
        sib.row.save()
