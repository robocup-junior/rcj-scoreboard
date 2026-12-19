"""The score actions of a judge screen's flows as the rule set's ``score_rules`` (spec D108).

:func:`compile` reads the v3 screen document (``doc["flows"]``: nodes and links, see
``.p9q/flow-contract.md``) and turns every score *act* (``set`` / ``add`` / ``raise``) with the
expression upstream of it into a rule of :mod:`rescue.rules.layout.score_rules`. Screen actions
(show, hide, switch, advance ...) stay in the document and score nothing.

An act runs when ANY of its inputs is true; a loop input is always true (``{"all": []}``). A
condition, comparison, And, Or or Not with nothing connected is false (``{"any": []}``), like in the
editor's preview. A source with no condition after it, a connection that comes round to the node
it started at, or a target that is not a number cannot be turned into a rule: :class:`FlowError`.
"""

from __future__ import annotations

import copy

from core.rule_graph.catalogue import list_fields
from rescue.judge.flows import RUN
from rescue.rules.layout import score_rules
from rescue.rules.layout.score_rules import amount_key

SOURCE_KEYS = {
    "m_kind": {"map": "kind"},
    "m_zone": {"map": "zone"},
    "m_victims": {"map": "victims"},
    "m_linear": {"map": "linear"},
    "r_clock": {"run": "clock"},
    "r_left": {"run": "left"},
    "r_round": {"run": "round"},
    "r_last": {"run": "last"},
}
DOS = {"set": "set", "add": "add", "raise": "at_least"}
ALWAYS, NEVER = {"all": []}, {"any": []}


class FlowError(ValueError):
    """A flow cannot be turned into score rules; the message is a plain sentence. ``flow`` and
    ``node`` say where (a flow key and a node id), for the editor to mark it."""

    def __init__(self, message: str, flow: str = "", node: str = ""):
        super().__init__(message)
        self.flow, self.node = flow, node


def flow_keys(doc: dict) -> list[str]:
    """The keys of ``doc["flows"]`` in the order rules come in: the Run flow, the groups in the
    document's order, any other flow by name."""
    flows = doc.get("flows") or {}
    groups = [g["id"] for g in doc.get("groups") or [] if g["id"] in flows]
    rest = sorted(k for k in flows if k != RUN and k not in groups)
    return ([RUN] if RUN in flows else []) + groups + rest


def compile(doc: dict, targets) -> list[dict]:
    """The ``score_rules`` of ``doc``'s flows, in a stable order (flow order, then node order). Ids
    are ``<flow key>.<act node id>``. ``targets``: :class:`rescue.judge.screen.Targets` (the rule
    set's inputs and controls and the stage's element types)."""
    blocks = {b["id"]: b for b in doc.get("blocks") or []}
    groups = {g["id"]: g for g in doc.get("groups") or []}
    rules = []
    for key in flow_keys(doc):
        flow = Flow(key, doc["flows"][key], blocks, groups, targets)
        for node in flow.nodes:
            if _is_score(node):
                rules += flow.rules(node)
    return rules


def _is_score(node: dict) -> bool:
    return node.get("type") == "act" and node.get("do") in DOS


class Flow:
    """One flow of the document: nodes by id and the inputs of each node, in link order."""

    def __init__(self, key, flow, blocks, groups, targets):
        self.key, self.blocks, self.targets = key, blocks, targets
        self.nodes = [n for n in flow.get("nodes") or [] if isinstance(n, dict)]
        self.by_id = {n["id"]: n for n in self.nodes}
        self.inputs: dict[str, list[str]] = {}
        self.memo: dict[str, tuple[dict, int]] = {}  # node id -> (its expression, its node count)
        for link in flow.get("links") or []:
            ins = self.inputs.setdefault(link.get("to"), [])
            if link.get("from") in self.by_id and link["from"] not in ins:
                ins.append(link["from"])
        group = groups.get(key)
        self.where = (
            "the Run flow"
            if key == RUN
            else f"the flow of group “{(group or {}).get('label', key)}”"
        )

    def fail(self, node: dict, text: str):
        raise FlowError(f"In {self.where}: {text}", self.key, node["id"])

    # the act ---------------------------------------------------------------------------------

    def rules(self, act: dict) -> list[dict]:
        """The rule(s) of a score act: one, or, for a field of a stretch list, one for every stretch
        list that has the field (the stretch lists of a Line graph are rows of one run, and a
        block names only one of them), in the graph's order. The target's rule has the id
        ``<flow>.<node>``, the others add ``.<input>``."""
        op = DOS[act["do"]]
        number = act.get("n")
        if not score_rules.whole(number) or number < 0:
            self.fail(act, "a score action needs a whole number, 0 or more.")
        target, field = self._target(act)
        inputs = [self._expr(i, act, ())[0] for i in self.inputs.get(act["id"], [])]
        scope = act.get("scope") or self._default_scope(target)
        if scope not in score_rules.SCOPES:
            self.fail(act, "a score action is for a stretch, a tile or the run.")
        expr = _any(inputs)
        out = []
        for name in self._alike(target, field):
            out.append(
                {
                    "id": f"{self.key}.{act['id']}" + (f".{name}" if name != target else ""),
                    "if": copy.deepcopy(expr),  # no object shared with the memo or the constants
                    "op": op,
                    "input": name,
                    **({"field": field} if field else {}),
                    score_rules.amount_key(op): number,
                    "scope": scope,
                }
            )
        return out

    def _alike(self, target: str, field: str | None) -> list[str]:
        rounds = self.targets.rounds()
        if not field or target not in rounds:
            return [target]
        has = [i for i in rounds if field in {f["key"] for f in list_fields(self.targets.nodes[i])}]
        return has or [target]

    def _target(self, act: dict) -> tuple[str, str | None]:
        tgt = act.get("tgt")
        if not isinstance(tgt, str) or tgt[:2] not in ("b:", "i:") or len(tgt) < 3:
            self.fail(act, "a score action needs a number to change.")
        ref = tgt[2:]
        if tgt[0] == "i":
            name, _, field = ref.partition(".")
            return name, field or None
        block = self.blocks.get(ref)
        link = (block or {}).get("link") or {}
        fed = self.targets.fed(link) if link else None
        if not fed:
            label = (block or {}).get("label", ref)
            self.fail(
                act, f"“{label}” is not linked to a number, so a score action cannot change it."
            )
        return fed, link.get("field")

    def _default_scope(self, target: str) -> str:
        rows = (self.targets.inputs.get(target) or {}).get("rows")
        if rows in ("stretches", "last_stretch"):
            return "stretch"
        return "tile" if rows == "element" else "run"

    # the expression --------------------------------------------------------------------------

    def _expr(self, node_id: str, act: dict, path: tuple) -> tuple[dict, int]:
        """``(expression, node count)`` of what ``node_id`` says; each node is worked out once."""
        if node_id in path:
            self.fail(act, "its connections come round to where they started.")
        if len(path) >= score_rules.MAX_DEPTH:
            self.fail(act, f"its conditions are nested more than {score_rules.MAX_DEPTH} deep.")
        if node_id not in self.memo:
            expr, size = self._build(self.by_id[node_id], act, (*path, node_id))
            if size > score_rules.MAX_NODES:
                self.fail(act, f"its conditions are more than {score_rules.MAX_NODES}.")
            self.memo[node_id] = expr, size
        return self.memo[node_id]

    def _build(self, node: dict, act: dict, path: tuple) -> tuple[dict, int]:
        ins = self.inputs.get(node["id"], [])
        match node.get("type"):
            case "loop":
                return ALWAYS, 1
            case "src":
                self.fail(act, "a source needs a condition or a comparison after it.")
            case "cond" | "cmp":
                src = self._source(ins, act)
                if src is None:
                    return NEVER, 1
                if node["type"] == "cmp":
                    return {"cmp": src, "op": node.get("op"), "n": node.get("n")}, 1
                return {
                    "isnot" if node.get("op") == "isnot" else "is": src,
                    "value": node.get("val"),
                }, 1
            case "and" | "or" | "not" as kind:
                if kind == "not":
                    ins = ins[:1]
                parts = [self._expr(i, act, path) for i in ins]
                if not parts and kind != "or":
                    return NEVER, 1
                key = {"and": "all", "or": "any"}.get(kind)
                children = [p[0] for p in parts]
                return ({key: children} if key else {"not": children[0]}), 1 + sum(
                    p[1] for p in parts
                )
        return self.fail(act, "a score action is connected to something that is not a condition.")

    def _source(self, ins: list[str], act: dict) -> dict | None:
        if not ins:
            return None
        src = self.by_id[ins[0]]
        if src.get("type") != "src":
            self.fail(act, "a condition must read a source.")
        if src.get("key") == "answer":
            return {"answer": self._control(src, act)}
        if src.get("key") not in SOURCE_KEYS:
            self.fail(act, "a source is not one the score knows.")
        return dict(SOURCE_KEYS[src["key"]])

    def _control(self, src: dict, act: dict) -> str:
        block = self.blocks.get(src.get("block"))
        control = ((block or {}).get("link") or {}).get("control")
        if (
            block is None
            or block.get("kind") != "yesno"
            or control not in getattr(self.targets, "controls", {})
        ):
            label = (block or {}).get("label") or src.get("block") or "A block"
            self.fail(act, f"Block {label} is not a Yes/No question with rules.")
        return control


def _any(inputs: list[dict]) -> dict:
    """The act's inputs OR-ed: a loop (always) wins, one input is itself."""
    if ALWAYS in inputs:
        return ALWAYS
    return inputs[0] if len(inputs) == 1 else {"any": inputs}


#: What the code before score rules applies the same way: an ``add`` or ``set`` on the control's own
#: row. ``per`` of the control -> the scope the rule has and whether it names a list field.
_MIRRORED = {"round": ("stretch", True), "run": ("run", False)}


def mirror_when(controls: dict, score_rules: list) -> dict:
    """``controls`` with each question's legacy ``when`` kept for the code before score rules
    (spec D108, revert safety): the rules without ``"mirror": true`` stay as they are and the
    mirrors are worked out again from ``score_rules``, one per rule in rule order. A score rule
    is mirrored when its condition is exactly one answer of a control (``{"is": {"answer": id},
    "value": "yes" | "no"}``), its op is ``add`` or ``set``, and its scope is the one the old rule
    applies in: ``stretch`` on a field for a question asked per round, ``run`` on a count for one
    asked per run. Anything else (``at_least``, And/Or/Not, comparisons, map and run facts, the
    answer of another question, a tile) is not expressible and has no mirror. Idempotent; the
    argument is not changed."""
    mirrors: dict[str, list[dict]] = {}
    for rule in score_rules:
        cond = rule.get("if") or {}
        src = cond.get("is") if set(cond) == {"is", "value"} else None
        control = (
            (controls.get(src["answer"]) or {})
            if isinstance(src, dict) and set(src) == {"answer"}
            else {}
        )
        scope, has_field = _MIRRORED.get(control.get("per"), (None, None))
        if (
            rule.get("op") not in ("add", "set")
            or cond.get("value") not in ("yes", "no")
            or rule.get("scope") != scope
            or bool(rule.get("field")) != has_field
        ):
            continue
        key = amount_key(rule["op"])
        action = {
            "op": rule["op"],
            "input": rule["input"],
            **({"field": rule["field"]} if rule.get("field") else {}),
            key: rule[key],
        }
        mirrors.setdefault(src["answer"], []).append(
            {"is": cond["value"] == "yes", "do": [action], "mirror": True}
        )
    out = {}
    for cid, control in controls.items():
        control = copy.deepcopy(control)
        kept = [r for r in control.get("when") or [] if not r.get("mirror")]
        if kept or cid in mirrors or "when" in control:
            control["when"] = kept + mirrors.get(cid, [])
        out[cid] = control
    return out
