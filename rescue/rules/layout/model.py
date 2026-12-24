"""The stored layout of a rule set: how each input is entered, and the controls with their rules.

The score-affecting part (:func:`scoring_part`: how each input is entered, the rules of controls and the
score rules of the judge screen's flows)
belongs to the rule-set version; the rest is cosmetic. Element types are not part of a layout (spec
D60, D69): a type names the input it feeds (``link``) and lives in the map that uses it. A rule set
with no stored layout uses :func:`starter.starter` of its graph.
"""

from __future__ import annotations

import copy
import hashlib
import json

FORMAT = "rcj-judge-layout"
VERSION = 2


class LayoutFormatError(ValueError):
    """The stored layout is not one this code can read; the message is a plain sentence."""


#: The control that asks the judge whether a stretch's checkpoint was reached: only a stretch answered
#: Yes counts its tiles (:mod:`rescue.judge.values`).
CHECKPOINT = "reached"
#: The control that asks whether the robot reached the end of the course, on a map without an
#: evacuation zone (and so without an exit tick): only Yes counts the last stretch's tiles.
FINISHED = "finished"


def graph_hash(graph) -> str:
    from core.rule_graph import model as graph_model

    text = json.dumps(graph_model.canonical(graph), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def is_layout(data) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


def read(data) -> dict:
    """``data`` as a layout, or :class:`LayoutFormatError`. A higher version is refused, like the graph."""
    if not is_layout(data):
        raise LayoutFormatError("The judge screen is not in the layout format.")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != VERSION:
        raise LayoutFormatError(
            f"The judge screen layout is version {version}; this site reads version {VERSION}."
        )
    for key, kind in (("inputs", dict), ("controls", dict), ("score_rules", list)):
        if not isinstance(data.get(key, kind()), kind):
            raise LayoutFormatError(
                f"The judge screen layout's {key.replace('_', ' ')} are malformed."
            )
    return canonical(data)


def canonical(layout: dict) -> dict:
    """A deep copy with every section present (the element types of an older layout are dropped);
    hashed with ``json.dumps(sort_keys=True)``."""
    out = copy.deepcopy(layout)
    out.pop("element_types", None)
    out.setdefault("format", FORMAT)
    out.setdefault("version", VERSION)
    out.setdefault("graph_hash", "")
    out.pop("pages", None)  # the presentation lives in each stage's judge screen (spec D108)
    for key in ("inputs", "controls"):
        out[key] = dict(out.get(key) or {})
    out["score_rules"] = list(out.get("score_rules") or [])
    return out


def scoring_part(layout: dict) -> dict:
    """What of ``layout`` the evaluator reads; a change here is a new rule version. A mirror rule of
    ``when`` (``"mirror": true``, :func:`rescue.judge.flow_rules.mirror_when`) is left out: it copies a
    score rule. A control that
    fills nothing and has no rule beyond *advance* scores nothing: it is not here, unless a score
    rule reads its answer (then its ``per`` is, which says at which row) or it is the checkpoint
    question, whose Yes counts the stretch's tiles. The
    ``score_rules`` are here in order (a later set wins) without their ids, and only when there are
    any, so a layout without them keeps the hash it had."""
    controls = {}
    rules = [{k: v for k, v in r.items() if k != "id"} for r in layout.get("score_rules") or []]
    read = {
        src["answer"]
        for rule in rules
        for src in _sources(rule.get("if"))
        if isinstance(src, dict) and isinstance(src.get("answer"), str)
    }
    for cid, c in (layout.get("controls") or {}).items():
        when = [
            {"is": rule.get("is"), "do": do}
            for rule in (c.get("when") or [])
            if not rule.get("mirror")  # the copy of a score rule, which is hashed
            if (do := [a for a in rule.get("do", []) if a.get("op") != "advance"])
        ]
        part = {"fills": c.get("fills"), "when": when}
        if cid in read:
            part["per"] = c.get("per")
        if part["fills"] or when or cid in read or cid in (CHECKPOINT, FINISHED):
            controls[cid] = part
    part = {"controls": controls, "inputs": layout.get("inputs", {})}
    if rules:
        part["score_rules"] = rules
    return part


def _sources(expr):
    """Every source dict an expression of a score rule reads."""
    if not isinstance(expr, dict):
        return
    for key in ("is", "isnot", "cmp"):
        if key in expr:
            yield expr[key]
    for key in ("all", "any"):
        for child in expr.get(key) or ():
            yield from _sources(child)
    if "not" in expr:
        yield from _sources(expr["not"])


def effective(graph: dict, stored) -> dict:
    """The layout in force: the stored one, or the starter of ``graph`` when none is stored. An
    input, or a field of a list, added to the graph after the layout was stored is entered as the
    starter says; a stored field the graph no longer has is dropped."""
    from rescue.rules.layout.starter import starter, starter_inputs

    if not stored:
        return starter(graph)
    out = read(stored)
    inputs = starter_inputs(graph)
    for ident, mine in out["inputs"].items():
        base = inputs.get(ident, {})
        if "fields" in base:
            stored_sides = mine.get("fields") or {}
            mine["fields"] = {k: stored_sides.get(k, side) for k, side in base["fields"].items()}
    out["inputs"] = {**inputs, **out["inputs"]}
    return out
