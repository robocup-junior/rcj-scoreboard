"""The Checks of a screen's flows: Must fix (Save is refused), To do and Note, each with the region a
click goes to (``node:<flow key>:<node id>``, ``flow:<flow key>``, ``grp:<id>`` or ``blk:<id>``, the last
two with ``#<field>`` for the field to focus).

The same rules the prototype's ``flowChecks`` has, worked out from the (resolved) screen document: the
designer's Checks card, the stage's To do count and :func:`rescue.judge.designer_save.save` all read
this one list. ``linked`` is False for a library template, which links nothing and is drawn on no
map: the checks that need the stage's rules or map are left out.
"""

from __future__ import annotations

from rescue.judge import flows, tiles
from rescue.judge.flows import RUN

LEVEL_MUST, LEVEL_TODO, LEVEL_NOTE = "must", "todo", "note"
OVER = {
    "stretches": "For each stretch of the route",
    "tiles": "For each tile the judge picks",
    "once": "Once for the whole run",
}
SCOPE = {"stretch": "this stretch", "tile": "this tile", "run": "the run"}
#: Block kinds whose answer a flow can read (a button's answer is "pressed").
ANSWERING = ("yesno", "checkbox", "button")


class _Doc:
    """The screen document with what the checks look up often."""

    def __init__(self, doc: dict, league: str, linked: bool, targets):
        self.doc, self.league, self.linked, self.targets = doc, league, linked, targets
        self.blocks = {b["id"]: b for b in doc["blocks"]}
        self.groups = {g["id"]: g for g in doc["groups"]}
        self.group_of = {m: g["id"] for g in doc["groups"] for m in g["members"]}
        self.shown = flows.shown_groups(doc)

    def pages_of(self, group_id: str) -> set[str]:
        slot = f"g:{flows.root_slot(self.doc, group_id)}"
        return {
            page
            for page, devices in self.doc["layouts"].items()
            if any(t["ref"] == slot for tiles_ in devices.values() for t in tiles_)
        }

    def target_name(self, ref: str | None) -> str | None:
        """What a target names (a block's or group's label, an input's name), None when nothing."""
        if not ref or ref[1:2] != ":":
            return None
        kind, ident = ref[0], ref[2:]
        if kind == "g":
            return f"group {self.groups[ident]['label'] or ident}" if ident in self.groups else None
        if kind == "b":
            return (self.blocks[ident]["label"] or ident) if ident in self.blocks else None
        if kind == "i":
            return self.input_name(ident)
        return None

    def input_name(self, ident: str) -> str | None:
        if self.targets is None:  # a library template is drawn on no rules: the id has to do
            return ident
        base, _, field = ident.partition(".")
        node = self.targets.nodes.get(base)
        if node is None:
            return None
        if field:
            from core.rule_graph.catalogue import list_fields

            found = {f["key"]: f for f in list_fields(node)} if node["type"] == "list" else {}
            if field not in found:
                return None
            return found[field].get("label") or field
        return node.get("label") or base


def _src_label(d: _Doc, n: dict, key: str) -> str:
    if n["key"] != "answer":
        return flows.SOURCES[n["key"]]["label"]
    b = d.blocks.get(n.get("block") or "")
    if b is None:
        return "Pick a block"
    g = d.groups.get(d.group_of.get(b["id"], ""))
    label = b["label"] or b["id"]
    return f"{g['label']} › {label}" if g and g["id"] != key and key != RUN else label  # noqa: RUF001


def _opts(flow: dict, n: dict, ix: dict) -> list:
    source = (flows.ins(flow, n["id"], ix) or [None])[0]
    if source and source["type"] == "src":
        return flows.SOURCES[source["key"]].get("options") or flows.YES_NO
    return flows.YES_NO


def _title(d: _Doc, flow: dict, n: dict, key: str, ix: dict) -> str:
    match n["type"]:
        case "loop":
            return OVER[n["over"]]
        case "src":
            return _src_label(d, n, key)
        case "cond":
            val = dict(_opts(flow, n, ix)).get(n["val"], n["val"])
            return f"is {val}"
        case "cmp":
            return f"compare {n['op']} {n['n']}"
        case "and" | "or" | "not":
            return n["type"].capitalize()
        case "act":
            return _act_text(d, n)
    return "?"


def _act_text(d: _Doc, a: dict) -> str:
    target = d.target_name(a["tgt"]) or "…"
    scope = SCOPE.get(a.get("scope") or "stretch", "this stretch")
    match a["do"]:
        case "show" | "hide" | "enable" | "disable":
            return f"{flows.ACT_LABELS[a['do']]} {target}"
        case "switch":
            return f"Switch {'the run' if a.get('scope') == 'run' else 'this tile'} to {target}"
        case "advance" | "back":
            return flows.ACT_LABELS[a["do"]]
        case "set":
            return f"Set {target} of {scope} to {a['n']}"
        case "add":
            return f"Add {a['n']} to {target} of {scope}"
        case "raise":
            return f"Raise {target} of {scope} to at least {a['n']}"
    return "?"


def _has_cycle(flow: dict) -> bool:
    out: dict[str, list[str]] = {}
    for link in flow["links"]:
        out.setdefault(link["from"], []).append(link["to"])
    state: dict[str, int] = {}

    def visit(node: str) -> bool:
        state[node] = 1
        for nxt in out.get(node, ()):
            if state.get(nxt) == 1 or (state.get(nxt) is None and visit(nxt)):
                return True
        state[node] = 2
        return False

    return any(state.get(n["id"]) is None and visit(n["id"]) for n in flow["nodes"])


def flow_checks(doc: dict, *, league: str, linked: bool = True, targets=None) -> list[dict]:
    """The Checks of every flow of ``doc`` (a resolved screen) plus the ones about groups and
    blocks the flows decide: ``[{"level", "text", "sel"}]``. ``targets``: the stage's
    :class:`rescue.judge.screen.Targets` (rule inputs); None for a library template."""
    d = _Doc(doc, league, linked, targets if linked else None)
    found: list[dict] = []
    for key in (RUN, *(g["id"] for g in doc["groups"])):
        flow = doc["flows"].get(key) or flows.empty_flow()
        ix = flows.in_index(flow)
        for n in flow["nodes"]:
            for level, text in _node_checks(d, flow, n, key, ix):
                found.append({"level": level, "text": text, "sel": f"node:{key}:{n['id']}"})
        if _has_cycle(flow):
            name = "The Run flow" if key == RUN else f"The flow of {d.groups[key]['label']}"
            found.append(
                {
                    "level": LEVEL_MUST,
                    "text": f"{name} has nodes that feed each other in a circle. Remove a link.",
                    "sel": f"node:{key}:{flow['nodes'][0]['id']}"
                    if flow["nodes"]
                    else f"flow:{key}",
                }
            )
    found += _group_checks(d)
    return found


def _node_checks(d: _Doc, flow: dict, n: dict, key: str, ix: dict):
    inputs = flows.ins(flow, n["id"], ix)
    name = _title(d, flow, n, key, ix)
    kind = n["type"]
    if kind == "loop":
        if key != RUN:
            yield LEVEL_MUST, f"“{name}” is a loop. Loops belong in the Run flow."
        if n["until"] == "never":
            yield LEVEL_MUST, f"Loop “{name}” has no exit. Choose when it stops."
        if n["over"] == "stretches" and d.league == "maze":
            yield LEVEL_MUST, "The Maze map has no stretches to loop over."
        if n["over"] == "tiles" and d.league == "line":
            yield (
                LEVEL_NOTE,
                "This loop repeats for each tile: its groups are not on a Line run's page, only "
                "in a tapped tile's pop-up, and cannot ask about a stretch.",
            )
    if kind in ("cond", "cmp", "not"):
        if not inputs:
            yield LEVEL_TODO, f"“{name}” has no input. Connect a source to it."
        elif len(inputs) > 1:
            yield LEVEL_MUST, f"“{name}” takes one input; it has {len(inputs)}."
    if kind in ("and", "or") and len(inputs) < 2:
        yield LEVEL_TODO, f"“{name}” needs two or more inputs."
    if kind in ("cond", "cmp") and inputs and inputs[0]["type"] == "src":
        spec = flows.SOURCES[inputs[0]["key"]]
        if kind == "cond" and spec["type"] == "num":
            yield LEVEL_MUST, f"“{_src_label(d, inputs[0], key)}” is a number: use a comparison."
        if kind == "cond" and spec["type"] == "enum" and n["val"] not in dict(_opts(flow, n, ix)):
            yield LEVEL_MUST, f"“{name}”: choose one of the answers of its source."
        if kind == "cmp" and spec["type"] != "num":
            yield LEVEL_MUST, f"“{_src_label(d, inputs[0], key)}” is not a number: use “is”."
    if kind == "cmp" and n["n"] is None:
        yield LEVEL_MUST, f"“{name}”: enter a whole number."
    if kind == "src" and d.league not in flows.SOURCES[n["key"]]["leagues"]:
        yield (
            LEVEL_MUST,
            f"“{flows.SOURCES[n['key']]['label']}” is not a fact of a "
            f"{'Line' if d.league == 'line' else 'Maze'} run. Delete this source.",
        )
    if kind == "src" and n["key"] == "answer":
        yield from _answer_checks(d, n, key)
    if kind == "act":
        yield from _act_checks(d, flow, n, key, inputs, name, ix)


def _answer_checks(d: _Doc, n: dict, key: str):
    block = d.blocks.get(n.get("block") or "")
    if block is None:
        yield LEVEL_MUST, "Pick a block for this source."
        return
    label = block["label"] or block["id"]
    if block["kind"] not in ANSWERING:
        yield (
            LEVEL_MUST,
            f"“{label}” has no answer to read: only Yes/No, Checkbox and Button blocks do.",
        )
        return
    if key == RUN:
        return
    group = d.groups.get(d.group_of.get(block["id"], ""))
    if group is None:
        yield LEVEL_NOTE, f"“{label}” is in no group."
    elif group["id"] != key:
        mine, theirs = d.pages_of(key), d.pages_of(group["id"])
        missing = sorted(mine - theirs)
        if not mine or missing or not theirs:
            where = tiles.PAGE_NAMES[missing[0]] + " page" if missing else "same page"
            yield (
                LEVEL_MUST,
                f"Source “{group['label']} › {label}”: group {group['label']} is not on the "  # noqa: RUF001
                f"{where} where group {d.groups[key]['label']} is shown, so the judge cannot "
                "have answered it.",
            )


def _act_checks(d: _Doc, flow: dict, n: dict, key: str, inputs: list, name: str, ix: dict):
    if not inputs:
        yield LEVEL_TODO, f"“{name}” never runs. Connect a condition (or a loop) to it."
    if any(link["from"] == n["id"] for link in flow["links"]):
        yield LEVEL_MUST, f"“{name}” is an action: nothing can follow it. Remove the link."
    do, tgt = n["do"], n["tgt"] or ""
    wanted = {
        "show": "bg",
        "hide": "bg",
        "enable": "b",
        "disable": "b",
        "switch": "g",
    }.get(do, "bi" if do in flows.SCORE_ACTS else "")
    if wanted and not (tgt[:1] in wanted and tgt[1:2] == ":" and d.target_name(tgt)):
        yield LEVEL_MUST, f"“{flows.ACT_LABELS[do]}” needs a target."
    if do not in flows.SCORE_ACTS:
        return
    if n["n"] is None or n["n"] < 0:
        yield LEVEL_MUST, f"“{name}”: enter a whole number, 0 or more."
    scope = n.get("scope") or "stretch"
    if scope == "stretch" and d.league == "maze":
        yield LEVEL_MUST, f"“{name}”: the Maze map has no stretches. Choose this tile or the run."
    if key != RUN and key not in d.shown:
        group = d.groups[key]["label"]
        yield (
            LEVEL_MUST,
            f"Score action “{name}” sits in group {group}, which the Run flow never shows. "
            "It cannot run.",
        )
    if key == RUN:
        yield LEVEL_NOTE, "Score actions belong in a group's flow, next to the blocks they read."
    if d.linked and tgt[:2] == "b:" and d.target_name(tgt):
        link = d.blocks[tgt[2:]]["link"] or {}
        if "input" not in link and "element_type" not in link:
            yield LEVEL_MUST, f"“{name}”: {d.blocks[tgt[2:]]['label']} is linked to no rule input."
    if d.linked:
        for block_id in sorted(flows.upstream_answers(flow, n["id"], ix)):
            block = d.blocks.get(block_id)
            if block and not (block["kind"] == "yesno" and "control" in (block["link"] or {})):
                yield (
                    LEVEL_MUST,
                    f"“{name}” reads the answer of “{block['label'] or block_id}”, which is not "
                    "a Yes/No question with rules. A score action can only read those.",
                )


def _placed_switch_checks(d: _Doc) -> list[dict]:
    """A group a switch draws in a shown group's tile needs no tile of its own, and one it has does harm."""
    placed = flows.placed_groups(d.doc)
    found: dict[str, dict] = {}
    switches = [
        (flows.root_slot(d.doc, source, placed), (act["tgt"] or "")[2:])
        for source in d.groups
        for act in flows.acts(d.doc["flows"][source], "switch")
    ]
    if run_host := flows.run_host(d.doc, placed):
        switches += [(run_host, target) for target in flows.run_switches(d.doc)]
    for host, target in switches:
        if target not in placed or target == host or host in found:  # a pair: one is enough
            continue
        if not flows.run_shows(d.doc, host):
            continue
        page, device = next(
            (page, device)
            for page, devices in d.doc["layouts"].items()
            for device, arr in devices.items()
            if any(t["ref"] == f"g:{target}" for t in arr)
        )
        name = d.groups[target]["label"] or target
        host_name = d.groups[host]["label"] or host
        advice = (
            "the judge can see it twice. Remove the switch, or both its tile and its Run flow step."
            if flows.run_shows(d.doc, target)
            else "its own tile never shows, and its answers are kept once per run. Remove its tile."
        )
        found[target] = {
            "level": LEVEL_TODO,
            "text": f"{name} is placed and also replaces {host_name} via a switch: {advice}",
            "sel": f"tile:g:{target}@{device}/{page}",
        }
    return list(found.values())


def _group_checks(d: _Doc) -> list[dict]:
    found = []
    #: The blocks whose answer a flow reads.
    answers = {
        n["block"]
        for flow in d.doc["flows"].values()
        for n in flow["nodes"]
        if n["type"] == "src" and n["key"] == "answer" and n.get("block")
    }
    for g in d.doc["groups"]:
        if g["id"] in d.shown:
            continue
        scored = any(a["do"] in flows.SCORE_ACTS for a in flows.acts(d.doc["flows"][g["id"]]))
        read = answers & set(g["members"])
        label = g["label"] or g["id"]
        if scored or read:
            found.append(
                {
                    "level": LEVEL_MUST,
                    "text": f"Group {label} does something or is read by a flow, but the Run flow never shows it.",
                    "sel": "flow:run",  # the Run flow has no step that shows it
                }
            )
        else:
            found.append(
                {
                    "level": LEVEL_NOTE,
                    "text": f"The Run flow does not show group {label}, so the judge never sees it.",
                    "sel": "flow:run",  # the Run flow has no step that shows it
                }
            )
    found += _placed_switch_checks(d)
    revealed, filled = set(), set()  # blocks a flow shows, and blocks a score action fills
    for flow in d.doc["flows"].values():
        ix = flows.in_index(flow)
        for a in flows.acts(flow):
            if (a["tgt"] or "")[:2] == "b:" and flows.ins(flow, a["id"], ix):
                if a["do"] == "show":
                    revealed.add(a["tgt"][2:])
                elif a["do"] in flows.SCORE_ACTS:
                    filled.add(a["tgt"][2:])
    for b in d.doc["blocks"]:
        if b.get("start_hidden") and b["id"] not in revealed:
            label = b["label"] or b["id"]
            role = (
                None  # the flow enters it, so nothing is lost
                if b["id"] in filled
                else "scores"
                if b.get("link")
                else "is read by a flow"
                if b["id"] in answers
                else None
            )
            found.append(
                {
                    "level": LEVEL_MUST if role else LEVEL_NOTE,
                    "text": f"{label} {role} but is hidden at the start and no flow shows it, "
                    "so the judge can never enter it."
                    if role
                    else f"{label} is hidden at the start and no flow shows it.",
                    "sel": f"blk:{b['id']}#hidden",
                }
            )
    return found


def _where(doc: dict, rule_id: str) -> tuple[str, str] | None:
    """The ``(flow key, act node id)`` a compiled rule (id ``<flow key>.<node id>[.<input>]``) came from."""
    for key in sorted(doc["flows"], key=len, reverse=True):
        if rule_id.startswith(key + "."):
            node_id = rule_id[len(key) + 1 :].split(".")[0]
            if any(n["id"] == node_id for n in doc["flows"][key]["nodes"]):
                return key, node_id
    return None


def rule_checks(doc: dict, rules: list[dict], targets, league: str) -> list[dict]:
    """Must fix for the compiled ``rules`` the rule set would refuse (a scope that does not fit its
    input, a field that is no number, a value outside its limits, too many rules), each marked on
    the action that made it. Save is refused while any is open."""
    from rescue.rules.layout import check as layout_check
    from rescue.rules.layout import score_rules

    d = _Doc(doc, league, True, targets)
    base = {"controls": targets.controls, "inputs": targets.inputs}
    found = []
    if len(rules) > score_rules.MAX_RULES:
        first = _where(doc, rules[score_rules.MAX_RULES].get("id", ""))  # the action that goes over
        found.append(
            {
                "level": LEVEL_MUST,
                "text": f"The flows make {len(rules)} score rules; at most {score_rules.MAX_RULES}.",
                "sel": f"node:{first[0]}:{first[1]}" if first else "flow:run",
            }
        )
    for rule in rules[: score_rules.MAX_RULES]:
        problems = layout_check.must_fix(
            layout_check._check_score_rules({**base, "score_rules": [rule]}, targets.nodes)
        )
        where = _where(doc, rule.get("id", ""))
        for p in problems:
            text = p.message.partition(": ")[2] or p.message
            if where:
                key, node_id = where
                flow = doc["flows"][key]
                act = next(n for n in flow["nodes"] if n["id"] == node_id)
                text = f"“{_act_text(d, act)}”: {text}"
            found.append(
                {
                    "level": LEVEL_MUST,
                    "text": text,
                    "sel": f"node:{where[0]}:{where[1]}" if where else "flow:run",
                }
            )
    return found
