"""Problems of a layout against its graph: Must fix (it cannot score), To do (a judge cannot
enter something yet), Note (harmless). One count function: every screen words them the same."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.utils.translation import gettext as _

from core.rule_graph.units import whole
from rescue.rules.layout.starter import INPUT_TYPES

MUST, TODO, NOTE = "must", "todo", "note"

#: How the judge may enter an input, by its node type.
ENTER = {
    "tick": ("panel", "map", "flow"),
    "ticks": ("map", "panel"),
    "count": ("panel", "derived"),
    "capped": ("panel", "derived"),
    "time": ("clock",),
    "list": ("rows",),
}
ROWS = ("stretches", "last_stretch", "added", "element")
ELEMENT_INPUTS = ("ticks", "list")


@dataclass
class Problem:
    level: str
    code: str
    message: str
    input: str = ""
    element_type: str = ""
    extra: dict = field(default_factory=dict)

    def as_json(self) -> dict:
        return {
            "level": self.level,
            "code": self.code,
            "message": self.message,
            "input": self.input,
            "element_type": self.element_type,
        }


def _label(node: dict) -> str:
    return str(node.get("label") or node["id"])


def _list_fields(node: dict) -> dict[str, dict]:
    return {
        f["key"]: f
        for f in (node.get("settings") or {}).get("fields", [])
        if isinstance(f, dict) and "key" in f
    }


def check(layout: dict, graph: dict) -> list[Problem]:
    found: list[Problem] = []
    nodes = {n["id"]: n for n in graph["nodes"] if n.get("type") in INPUT_TYPES}
    inputs = layout.get("inputs", {})

    for node_id, entry in inputs.items():
        node = nodes.get(node_id)
        if node is None:
            found.append(
                Problem(
                    NOTE,
                    "input-removed",
                    _("“%(input)s” was removed from the rules.") % {"input": node_id},
                    node_id,
                )
            )
            continue
        found += _check_entry(node, entry)

    for node_id, node in nodes.items():
        if node_id in inputs:
            continue
        if node["type"] in ELEMENT_INPUTS:
            found.append(
                Problem(
                    TODO,
                    "input-no-element",
                    _(
                        "“%(input)s” needs an element type; until there is one it is 0 for every run."
                    )
                    % {"input": _label(node)},
                    node_id,
                )
            )
        else:
            found.append(
                Problem(
                    TODO,
                    "input-not-placed",
                    _("“%(input)s” is on no page; it shows under Other inputs.")
                    % {"input": _label(node)},
                    node_id,
                )
            )
    found += _check_controls(layout, nodes)
    return found


def _check_entry(node, entry) -> list[Problem]:
    node_id, kind = node["id"], node["type"]
    enter = "rows" if kind == "list" else entry.get("enter")
    out = []
    if enter not in ENTER[kind]:
        return [
            Problem(
                MUST,
                "input-enter",
                _("“%(input)s” cannot be entered that way.") % {"input": _label(node)},
                node_id,
            )
        ]
    if kind == "list":
        rows = entry.get("rows")
        if rows not in ROWS:
            return [
                Problem(
                    MUST,
                    "list-no-rows",
                    _("“%(input)s” has no row source.") % {"input": _label(node)},
                    node_id,
                )
            ]
        fields = _list_fields(node)
        for key in entry.get("fields", {}):
            if key not in fields:
                out.append(
                    Problem(
                        MUST,
                        "list-field",
                        _("“%(input)s” has no field “%(field)s”.")
                        % {"input": _label(node), "field": key},
                        node_id,
                    )
                )
    return out


def _control_target(action, nodes):
    """``(node, "")``, or ``(None, sentence)`` with the control's name still to fill in."""
    node = nodes.get(action.get("input"))
    if node is None:
        return None, _("A rule of “%(control)s”: its input is not in the rules.")
    if node["type"] not in ("count", "capped", "list"):
        return None, _("A rule of “%(control)s”: that input is not a number.")
    if node["type"] == "list" and action.get("field") not in _list_fields(node):
        return None, _("A rule of “%(control)s”: that field is not in the list.")
    return node, ""


def _limits(node, action):
    settings = node.get("settings") or {}
    if node["type"] == "list":
        settings = _list_fields(node).get(action.get("field"), {})
    return whole(settings.get("min")), whole(settings.get("max"))


def _check_controls(layout, nodes) -> list[Problem]:
    out, setters = [], {}
    for cid, control in layout.get("controls", {}).items():
        name = {"control": control.get("label", cid)}
        if fills := control.get("fills"):
            node = nodes.get(fills.get("input")) if isinstance(fills, dict) else None
            if (
                node is None
                or node["type"] != "list"
                or fills.get("field") not in _list_fields(node)
            ):
                out.append(
                    Problem(
                        MUST,
                        "control-fills",
                        _("“%(control)s” fills a field the rules do not have.") % name,
                        "",
                    )
                )
        for rule in control.get("when") or []:
            for action in rule.get("do") or []:
                op = action.get("op")
                if op == "advance":
                    continue
                node, why = _control_target(action, nodes)
                if node is None:
                    out.append(
                        Problem(
                            MUST,
                            "control-target",
                            why % name,
                            action.get("input", ""),
                        )
                    )
                    continue
                amount = action.get("n" if op == "add" else "value")
                low, high = _limits(node, action)
                if not isinstance(amount, int) or isinstance(amount, bool):
                    out.append(
                        Problem(
                            MUST,
                            "control-value",
                            _("A rule of “%(control)s” needs a whole number.") % name,
                            node["id"],
                        )
                    )
                elif op == "set" and (
                    (low is not None and amount < low) or (high is not None and amount > high)
                ):
                    out.append(
                        Problem(
                            MUST,
                            "control-value",
                            _("A rule of “%(control)s” sets a value outside the limits.") % name,
                            node["id"],
                        )
                    )
                if op == "set":
                    setters.setdefault(node["id"], set()).add(cid)
    for node_id, owners in setters.items():
        if len(owners) > 1:
            out.append(
                Problem(
                    NOTE,
                    "control-set-twice",
                    _("Two controls set the same input; the later one wins."),
                    node_id,
                )
            )
    return out


def must_fix(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.level == MUST]


def to_do_count(problems: list[Problem]) -> int:
    """The one count every screen shows as "N inputs are not set up yet"."""
    return sum(1 for p in problems if p.level == TODO)
