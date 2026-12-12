"""Problems of a layout against its graph: Must fix (it cannot score), To do (a judge cannot
enter something yet), Note (harmless). One count function: every screen words them the same."""

from __future__ import annotations

from dataclasses import dataclass, field

from rescue.rules.graph.units import whole
from rescue.rules.layout import element_types as et
from rescue.rules.layout import model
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
    types = model.element_types(layout)
    inputs = layout.get("inputs", {})

    for type_id, t in types.items():
        scored = t.get("scored_by")
        if not scored:
            continue
        node = nodes.get(scored.get("input"))
        if node is None:
            found.append(
                Problem(
                    MUST,
                    "type-input-missing",
                    f"“{t.get('name', type_id)}” feeds an input the rules no longer have.",
                    element_type=type_id,
                )
            )
            continue
        if node["type"] not in ELEMENT_INPUTS:
            found.append(
                Problem(
                    MUST,
                    "type-input-kind",
                    f"“{t.get('name', type_id)}” cannot feed “{_label(node)}”: that is not a ticks or list input.",
                    node["id"],
                    type_id,
                )
            )
        values = scored.get("values") or {}
        fields = _list_fields(node)
        for key in values:
            if node["type"] != "list" or key not in fields:
                found.append(
                    Problem(
                        MUST,
                        "type-value-field",
                        f"“{t.get('name', type_id)}” gives a value to “{key}”, which “{_label(node)}” does not have.",
                        node["id"],
                        type_id,
                    )
                )

    for type_id, t in types.items():
        found += _check_attributes(type_id, t)

    fed: set[str] = set()
    for node_id, entry in inputs.items():
        node = nodes.get(node_id)
        if node is None:
            found.append(
                Problem(NOTE, "input-removed", f"“{node_id}” was removed from the rules.", node_id)
            )
            continue
        found += _check_entry(node, entry, layout, types, fed)

    for node_id, node in nodes.items():
        if node_id in inputs:
            continue
        if node["type"] in ELEMENT_INPUTS:
            found.append(
                Problem(
                    TODO,
                    "input-no-element",
                    f"“{_label(node)}” needs an element type; until there is one it is 0 for every run.",
                    node_id,
                )
            )
        else:
            found.append(
                Problem(
                    TODO,
                    "input-not-placed",
                    f"“{_label(node)}” is on no page; it shows under Other inputs.",
                    node_id,
                )
            )
    found += _check_controls(layout, nodes)
    return found


def _check_attributes(type_id: str, t: dict) -> list[Problem]:
    """What a type says about its placements: an attribute of a kind this site does not know is only
    shown read only (Note); a rings attribute with no usable rule cannot give a state (Must fix)."""
    out, name = [], t.get("name", type_id)
    for attr in t.get("attributes") or []:
        kind = attr.get("kind")
        if kind not in et.ATTRIBUTE_KINDS:
            out.append(
                Problem(
                    NOTE,
                    "attribute-kind",
                    f"“{name}” has an attribute of a kind this site does not know ({kind}); the builder shows it read only.",
                    element_type=type_id,
                )
            )
        elif kind == "rings":
            rule = attr.get("rings")
            if not (
                isinstance(rule, dict)
                and isinstance(rule.get("colours"), dict)
                and isinstance(rule.get("states"), dict)
            ):
                out.append(
                    Problem(
                        MUST,
                        "attribute-rings",
                        f"“{name}” has rings with no colours and states to read a state from.",
                        element_type=type_id,
                    )
                )
    return out


def _check_entry(node, entry, layout, types, fed) -> list[Problem]:
    node_id, kind = node["id"], node["type"]
    enter = "rows" if kind == "list" else entry.get("enter")
    out = []
    if enter not in ENTER[kind]:
        return [
            Problem(MUST, "input-enter", f"“{_label(node)}” cannot be entered that way.", node_id)
        ]
    if kind == "list":
        rows = entry.get("rows")
        if rows not in ROWS:
            return [Problem(MUST, "list-no-rows", f"“{_label(node)}” has no row source.", node_id)]
        fields = _list_fields(node)
        for key in entry.get("fields", {}):
            if key not in fields:
                out.append(
                    Problem(MUST, "list-field", f"“{_label(node)}” has no field “{key}”.", node_id)
                )
    if (kind == "ticks" and enter == "map") or (kind == "list" and entry.get("rows") == "element"):
        names = entry.get("types") or []
        if not names:
            out.append(
                Problem(
                    TODO,
                    "input-no-element",
                    f"“{_label(node)}” needs an element type; until there is one it is 0 for every run.",
                    node_id,
                )
            )
        for type_id in names:
            t = types.get(type_id)
            if t is None or (t.get("scored_by") or {}).get("input") != node_id:
                out.append(
                    Problem(
                        MUST,
                        "input-type",
                        f"“{_label(node)}” names an element type that does not feed it.",
                        node_id,
                        type_id,
                    )
                )
            elif kind == "list":
                missing = [
                    k
                    for k, side in entry.get("fields", {}).items()
                    if side in ("map", "map-computed") and k not in et.fields_given(t)
                ]
                if missing:
                    out.append(
                        Problem(
                            MUST,
                            "type-values-missing",
                            f"“{t.get('name', type_id)}” must give a value for {', '.join(missing)}.",
                            node_id,
                            type_id,
                        )
                    )
    return out


def _control_target(action, nodes):
    node = nodes.get(action.get("input"))
    if node is None:
        return None, "its input is not in the rules"
    if node["type"] not in ("count", "capped", "list"):
        return None, "that input is not a number"
    if node["type"] == "list" and action.get("field") not in _list_fields(node):
        return None, "that field is not in the list"
    return node, ""


def _limits(node, action):
    settings = node.get("settings") or {}
    if node["type"] == "list":
        settings = _list_fields(node).get(action.get("field"), {})
    return whole(settings.get("min")), whole(settings.get("max"))


def _check_controls(layout, nodes) -> list[Problem]:
    out, setters = [], {}
    for cid, control in layout.get("controls", {}).items():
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
                        f"“{control.get('label', cid)}” fills a field the rules do not have.",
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
                            f"A rule of “{control.get('label', cid)}”: {why}.",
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
                            f"A rule of “{control.get('label', cid)}” needs a whole number.",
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
                            f"A rule of “{control.get('label', cid)}” sets a value outside the limits.",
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
                    "Two controls set the same input; the later one wins.",
                    node_id,
                )
            )
    return out


def must_fix(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.level == MUST]


def to_do_count(problems: list[Problem]) -> int:
    """The one count every screen shows as "N inputs are not set up yet"."""
    return sum(1 for p in problems if p.level == TODO)
