"""The Flow tab's graph editor, server side: the editor's form posts and their pop-ups.

The browser posts the editor's graph (nodes ``{id, type, label, pos, settings}``, see
:mod:`rescue.judge.flow_graph`) with the flow on show (``flow``) and the designer's draft (``payload``).
Every action is answered here with the contract of the rule graph editor (``core.rule_graph.editor_views``):

* ``check`` and ``connect``: JSON, from :mod:`rescue.judge.flow_graph`;
* ``node_form``, ``link_form``: the pop-up's HTML, drawn with the rule graph editor's templates
  (``templates/rule_graph/_graph_*.html``); ``mode=connect`` is a node's Connect pop-up. ``values`` (what is
  typed so far) redraws a pop-up whose choices depend on a field (``refresh``: the action, the source, the target);
* ``apply``: a pop-up's typed values read into the node, ``{"ok": true, "item", "notes", "removed_links"}`` or
  ``{"ok": false, "errors": {field: sentence}}``.

``state_of(payload)`` is the designer's state of the posted draft (``{}`` when it is refused): the screen's
blocks and groups, the rule's targets and the Checks. Nothing here reads or writes a stored screen.
"""

from __future__ import annotations

import functools
import json
import re

from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string

from core.rule_graph.fields import flat_choices
from core.web.widgets import PickGroup
from rescue.judge import flow_graph as fg
from rescue.judge import flows

OVER = {
    "stretches": "For each stretch of the route (from the map)",
    "tiles": "For each tile the judge picks (from the map)",
    "once": "Once for the whole run",
}
UNTIL = {
    "end": "the map has no more to go through",
    "sign": "Check and sign is pressed",
    "never": "never (no exit)",
}
SCOPE = {"stretch": "this stretch", "tile": "this tile", "run": "the whole run"}
SCREEN_ACTS = {
    "show": "Show",
    "hide": "Hide",
    "enable": "Enable",
    "disable": "Disable",
    "switch": "Switch group",
    "advance": "Advance to next stretch",
    "back": "Go back one stretch",
}
SCORE_ACTS = {"set": "Set … to N", "add": "Add N to …", "raise": "Raise … to at least N"}
ACT_HELP = {
    "show": "Makes the group or block visible.",
    "hide": "Hides it.",
    "enable": "Lets the judge use the block.",
    "disable": "Greys the block out.",
    "switch": "Draws another group's blocks in this group's tile.",
    "advance": "Closes the stretch and opens the next one.",
    "back": "Goes back to the stretch before.",
    "set": "Value = N, whatever was entered; the stepper is locked.",
    "add": "Value = what the judge entered plus N.",
}
LOCKED = "Score actions belong to the rule set: edit them on a stage."
#: The settings a pop-up may write.
EDITABLE = ("over", "until", "key", "block", "op", "val", "n", "do", "tgt", "scope")
_WHOLE = re.compile(r"-?[0-9]{1,12}")


@functools.cache
def _types() -> dict:
    return fg.palette()["types"]


def rg_type(settings: dict) -> str:
    """The palette type of a flow node's settings (``src_<key>``, ``act_<action>``, else the node type)."""
    base = settings.get("type")
    if base == "src":
        return f"src_{settings.get('key')}"
    return f"act_{settings.get('do')}" if base == "act" else str(base)


class Draft:
    """What a pop-up needs of the draft: the screen's blocks and groups, the rule's targets, the flow on show
    and its wires."""

    def __init__(self, graph: dict, key: str, state: dict, *, library: bool):
        screen = (state.get("bundle") or {}).get("screen") or {}
        self.blocks = screen.get("blocks", [])
        self.groups = screen.get("groups", [])
        self.targets = state.get("rule_targets", [])
        self.shared = state.get("shared_with", [])
        self.checks = state.get("checks", [])
        self.graph, self.key, self.library = graph, key, library
        self.nodes = fg._nodes(graph)

    def block(self, ident):
        return next((b for b in self.blocks if b.get("id") == ident), None)

    def group_of(self, block_id):
        return next((g for g in self.groups if block_id in g.get("members", [])), None)

    def answer_blocks(self) -> list[dict]:
        return [b for b in self.blocks if b.get("kind") in ("yesno", "checkbox", "button")]

    def block_choices(self) -> list:
        """The blocks a source may read; in a group's flow the group's own come first."""

        def named(b):
            g = self.group_of(b["id"])
            return f"{g['label']} \u203a {b['label']}" if g else b["label"]

        mine = next((g for g in self.groups if g.get("id") == self.key), None)
        blocks = self.answer_blocks()
        if mine is None:
            return [(b["id"], named(b)) for b in blocks]
        own = [(b["id"], b["label"]) for b in blocks if b["id"] in mine["members"]]
        other = [(b["id"], named(b)) for b in blocks if b["id"] not in mine["members"]]
        return _grouped(("This group", own), ("Another group", other))

    def cond_options(self, node_id: str) -> list:
        """The values an is / is not on node ``node_id`` may compare with: the options of the source wired into it."""
        for link in self.graph.get("links", []):
            if link["to"]["node"] == node_id:
                source = self.nodes.get(link["from"]["node"], {})
                found = source.get("type") == "src" and flows.SOURCES.get(source.get("key"))
                return [tuple(o) for o in ((found and found.get("options")) or flows.YES_NO)]
        return [tuple(o) for o in flows.YES_NO]

    def target_choices(self, do: str) -> list:
        blocks = [("b:" + b["id"], b["label"]) for b in self.blocks if b.get("kind") != "text"]
        groups = [("g:" + g["id"], "Group " + g["label"]) for g in self.groups]
        if do in ("show", "hide"):
            return _grouped(("Groups", groups), ("Blocks", blocks))
        if do in ("enable", "disable"):
            return blocks
        if do == "switch":
            return groups
        counters = [("b:" + b["id"], b["label"]) for b in self.blocks if b.get("kind") == "counter"]
        inputs = [(_ref(t), t["label"]) for t in self.targets]
        return _grouped(("Counter blocks", counters), ("Rule inputs", inputs))

    def scopes_for(self, ref) -> list[str]:
        """The scopes a score action on this target may have (the server's layout check)."""
        found = self._target(ref)
        if not found:
            return ["stretch", "tile", "run"]
        if found.get("field") or found.get("per_round_only"):
            return ["stretch"] if found.get("round") else ["tile"]
        return ["run", "tile"]

    def _target(self, ref) -> dict | None:
        if not isinstance(ref, str) or ref[:2] not in ("i:", "b:"):
            return None
        if ref[0] == "i":
            return next((t for t in self.targets if _ref(t) == ref), None)
        link = (self.block(ref[2:]) or {}).get("link") or {}
        return next(
            (
                t
                for t in self.targets
                if t["input"] == link.get("input")
                and (t.get("field") or None) == (link.get("field") or None)
            ),
            None,
        )


def _ref(target: dict) -> str:
    return "i:" + target["input"] + (f".{target['field']}" if target.get("field") else "")


def _grouped(*groups: tuple[str, list]) -> list:
    return [(PickGroup(name), items) for name, items in groups if items]


# --- the fields of a node ---------------------------------------------------------------------------


def _select(key, label, choices, *, refresh=False, help=""):
    return {
        "key": key,
        "label": label,
        "kind": "select",
        "choices": choices,
        "refresh": refresh,
        "help": help,
    }


def _number(key, label, help=""):
    return {
        "key": key,
        "label": label,
        "kind": "int",
        "choices": [],
        "refresh": False,
        "help": help,
    }


def _raise_help(n) -> str:
    n = flows._whole(n) or 0
    if n <= 0:
        return "Value = the larger of what the judge entered and 0: nothing changes."
    low = f"{max(0, n - 2)} becomes {n}" if n > 1 else f"0 becomes {n}"
    return f"Value = the larger of what the judge entered and {n}: {n + 1} stays {n + 1}, {low}."


def specs(s: dict, d: Draft, node_id: str) -> list[dict]:
    """The pop-up's fields for a node with settings ``s``: key, label, kind, choices, whether a change redraws the form."""
    base = s.get("type")
    if base == "loop":
        return [
            _select("over", "Loop over", list(OVER.items())),
            _select("until", "Until", list(UNTIL.items())),
        ]
    if base == "src":
        by_cat: dict[str, list] = {}
        for k, v in flows.SOURCES.items():
            by_cat.setdefault(v["cat"], []).append((k, v["label"]))
        out = [_select("key", "Source", _grouped(*by_cat.items()), refresh=True)]
        if s.get("key") == "answer":
            out.append(_select("block", "Block", d.block_choices()))
        return out
    if base == "cond":
        return [
            _select("op", "Operator", [("is", "is"), ("isnot", "is not")]),
            _select("val", "Value", d.cond_options(node_id)),
        ]
    if base == "cmp":
        return [_select("op", "Operator", [(x, x) for x in flows.OPS_CMP]), _number("n", "Number")]
    if base != "act":
        return []
    do = s.get("do")
    score = do in flows.SCORE_ACTS
    help = _raise_help(s.get("n")) if do == "raise" else ACT_HELP.get(do, "")
    out = [
        _select(
            "do",
            "Action",
            _grouped(
                ("Screen actions", list(SCREEN_ACTS.items())),
                ("Score actions", list(SCORE_ACTS.items())),
            ),
            refresh=True,
            help=help + ("" if score else " No score effect."),
        )
    ]
    if do not in ("advance", "back"):
        out.append(
            _select(
                "tgt",
                "Switch to group" if do == "switch" else "Target",
                d.target_choices(do),
                refresh=True,
            )
        )
    if do == "switch":
        out.append(
            _select(
                "scope", "Applies to", [("tile", "the selected tile"), ("run", "the whole run")]
            )
        )
    elif score:
        out.append(
            _select("scope", "Applies to", [(k, SCOPE[k]) for k in d.scopes_for(s.get("tgt"))])
        )
        out.append(_number("n", "Number"))
    return out


def fixed(s: dict, d: Draft, node_id: str) -> dict:
    """``s`` with the settings that depend on others made to agree (a new action gets a target it can have)."""
    s = dict(s)
    base = s.get("type")
    if base == "src":
        if s.get("key") == "answer":
            ids = [b["id"] for b in d.answer_blocks()]
            if s.get("block") not in ids:
                s["block"] = ids[0] if ids else None
        else:
            s.pop("block", None)
    elif base == "cond":
        options = [v for v, _ in d.cond_options(node_id)]
        s["op"] = s["op"] if s.get("op") in flows.OPS_IS else "is"
        if s.get("val") not in options:
            s["val"] = options[0]
    elif base == "cmp":
        s["op"] = s["op"] if s.get("op") in flows.OPS_CMP else "≥"
    elif base == "act" and s.get("do") in flows.ACTS:
        _fix_action(s, d)
    return s


def _fix_action(s: dict, d: Draft) -> None:
    do = s["do"]
    if do in ("advance", "back"):
        for k in ("tgt", "scope", "n"):
            s.pop(k, None)
        return
    allowed = flat_choices(d.target_choices(do))
    if s.get("tgt") not in allowed:
        s["tgt"] = allowed[0] if allowed else None
    if do == "switch":
        s["scope"] = s.get("scope") if s.get("scope") in ("tile", "run") else "tile"
        s.pop("n", None)
    elif do in flows.SCORE_ACTS:
        scopes = d.scopes_for(s["tgt"])
        s["scope"] = s.get("scope") if s.get("scope") in scopes else scopes[0]
        if s.get("n") in (None, ""):
            s["n"] = 3
    else:
        s.pop("scope", None)
        s.pop("n", None)


def _views(fields: list[dict], s: dict, errors: dict) -> list[dict]:
    return [
        {
            **f,
            "id": f"pf-{f['key']}",
            "value": "" if s.get(f["key"]) is None else str(s[f["key"]]),
            "error": errors.get(f["key"], ""),
        }
        for f in fields
    ]


def _typed(s: dict, values: dict) -> dict:
    """``s`` with the pop-up's typed ``values`` over it, only for what a pop-up may write."""
    return {**s, **{k: v for k, v in values.items() if k in EDITABLE and isinstance(v, str)}}


def read_values(s: dict, values: dict, d: Draft, node_id: str) -> tuple[dict, dict]:
    """``(new settings, {field: sentence})`` for the typed ``values`` on a node with settings ``s``."""
    typed = _typed(s, values)
    errors: dict[str, str] = {}
    new = dict(s)
    for f in specs(typed, d, node_id):
        key, raw = f["key"], typed.get(f["key"])
        if f["kind"] == "select":
            if raw not in flat_choices(f["choices"]):
                errors[key] = "Choose one from the list."
            else:
                new[key] = raw
        elif not isinstance(raw, str) or not _WHOLE.fullmatch(raw.strip()):
            errors[key] = "Enter a whole number."
        elif key == "n" and typed.get("do") in flows.SCORE_ACTS and int(raw) < 0:
            errors[key] = "Enter 0 or more."
        else:
            new[key] = int(raw)
    return (fixed(new, d, node_id) if not errors else new), errors


# --- the pop-ups ------------------------------------------------------------------------------------


def _title(node: dict) -> str:
    return str(node.get("label") or fg.kind_text(fg._settings(node)) or node.get("id"))


def _node_form(d: Draft, node: dict, values: dict | None) -> str:
    s = fg._settings(node)
    typed = fixed(_typed(s, values), d, node["id"]) if values is not None else s
    kind = _types().get(rg_type(typed), {})
    mine = [c for c in d.checks if c.get("sel") == f"node:{d.key}:{node['id']}"]
    notes = [{"message": c["text"]} for c in mine if c["level"] != "must"]
    locked = d.library and node["id"] in fg.locked(d.graph)
    if fg.is_score(s) and d.shared:
        notes.append(
            {
                "message": f"Shared with: {', '.join(d.shared)}. Changing this changes it for them too."
            }
        )
    if locked:
        notes.append({"message": LOCKED + " This one is kept with the template."})
    return render_to_string(
        "rule_graph/_graph_node_form.html",
        {
            "node": {"id": node["id"], "type": rg_type(typed)},
            "type_label": kind.get("label", ""),
            "blurb": kind.get("blurb", ""),
            "fields": _views(specs(typed, d, node["id"]), typed, {}),
            "errors": [{"message": c["text"]} for c in mine if c["level"] == "must"],
            "notes": notes,
            "can_remove": not locked,
        },
    )


def _connect_form(d: Draft, node: dict) -> str:
    here, links = node["id"], d.graph.get("links", [])
    blocks = []
    for port in fg.ports_of(fg._settings(node)):
        out = port["dir"] == "out"
        choices = []
        for other_id, other in d.nodes.items():
            if other_id == here:
                continue
            for far in fg.ports_of(other):
                if far["dir"] == port["dir"]:
                    continue
                a, b = (here, other_id) if out else (other_id, here)
                wanted = {"from_node": a, "from_port": "out", "to_node": b, "to_port": "in"}
                if fg.connect(d.graph, wanted, library=d.library)["ok"]:
                    name = _title(next(n for n in d.graph["nodes"] if n["id"] == other_id))
                    choices.append((f"{other_id}/{far['id']}", f"“{name}” · {far['label']}"))
        if not choices:
            continue
        count = sum(1 for k in links if k["from" if out else "to"]["node"] == here)
        if out:
            state = f"{port['label']}, output, {count} link{'' if count == 1 else 's'}"
        elif port["max"] is None:
            state = f"{port['label']}, {count} linked, no limit"
        else:
            state = (
                f"{port['label']}, {count} of {port['max']}, can take {port['max'] - count} more"
            )
        blocks.append(
            {
                "port": {"id": port["id"]},
                "direction": "to" if out else "from",
                "name": f"connect-{port['dir']}-{port['id']}",
                "state": state,
                "choices": sorted(choices, key=lambda c: c[1].lower()),
                "more": 0,
            }
        )
    return render_to_string(
        "rule_graph/_graph_connect_form.html",
        {"node": {"id": here}, "title": _title(node), "targets": blocks, "more_target_ports": 0},
    )


def _link_form(d: Draft, link: dict) -> str:
    a, b = (
        next((n for n in d.graph["nodes"] if n["id"] == link[k]["node"]), {})
        for k in ("from", "to")
    )
    return render_to_string(
        "rule_graph/_graph_link_form.html",
        {
            "link": link,
            "fields": [],
            "from_node": _title(a),
            "from_port": fg.OUT.get(fg._settings(a).get("type"), ("", "out"))[1],
            "to_node": _title(b),
            "to_port": fg.IN.get(fg._settings(b).get("type"), ((), "in"))[1],
            "type_label": fg.LINK_TYPES.get(link.get("type"), {}).get("label", ""),
            "errors": [],
            "notes": [],
        },
    )


def _apply(d: Draft, post) -> dict:
    values = json.loads(post.get("values", ""))
    if not isinstance(values, dict):
        raise ValueError("values")
    if post.get("link"):
        link = next((k for k in d.graph["links"] if k["id"] == post["link"]), None)
        if link is None:
            raise KeyError("link")
        return {"ok": True, "item": link}
    node = next((n for n in d.graph["nodes"] if n["id"] == post.get("node")), None)
    if node is None:
        raise KeyError("node")
    if d.library and node["id"] in fg.locked(d.graph):
        return {"ok": False, "errors": {"": LOCKED}}
    new, errors = read_values(fg._settings(node), values, d, node["id"])
    if errors:
        return {"ok": False, "errors": errors}
    node["settings"], node["type"] = new, rg_type(new)
    notes, gone = [], _drop_misfits(d.graph, node["id"])
    if gone:
        notes.append(
            f"Removed {len(gone)} link{'' if len(gone) == 1 else 's'} that no longer fit “{_title(node)}”."
        )
    return {"ok": True, "item": node, "notes": notes, "removed_links": gone}


def _drop_misfits(graph: dict, node_id: str) -> list[str]:
    """Take the links of a changed node out of ``graph`` where its kinds no longer fit; their ids."""
    nodes, gone = fg._nodes(graph), []
    for link in graph["links"]:
        a, b = nodes.get(link["from"]["node"]), nodes.get(link["to"]["node"])
        if (
            node_id in (link["from"]["node"], link["to"]["node"])
            and a is not None
            and b is not None
            and fg.wire_problem(a, b)
        ):
            gone.append(link["id"])
    graph["links"] = [k for k in graph["links"] if k["id"] not in gone]
    return gone


# --- the dispatch -----------------------------------------------------------------------------------


def _read_graph(text) -> dict:
    graph = json.loads(text)
    nodes, links = graph["nodes"], graph["links"]
    if len(nodes) > flows.MAX_NODES or len(links) > flows.MAX_LINKS:
        raise ValueError("too large")
    for n in nodes:
        str(n["id"])
    for link in links:
        str(link["from"]["node"]), str(link["to"]["node"])
    return graph


def handle(post, state_of, *, library: bool = False) -> HttpResponse:
    """The editor's form post (``post``: ``action``, ``graph``, and for the rest the ``flow`` key and the designer's
    ``payload``) as a response. ``state_of(payload)`` is the designer's state of that draft (``{}`` when it is refused)."""
    try:
        graph = _read_graph(post.get("graph"))
        action = post.get("action")
        if action == "connect":
            wanted = {k: post.get(k) for k in ("from_node", "from_port", "to_node", "to_port")}
            return JsonResponse(fg.connect(graph, wanted, library=library))
        if action in ("check", "node_form", "link_form", "apply"):
            payload = json.loads(post.get("payload") or "{}")
            state = state_of(payload) if isinstance(payload, dict) else {}
            key = str(post.get("flow", ""))
            if action == "check":
                return JsonResponse(fg.check(graph, key, state.get("checks", [])))
            return _popup(action, post, Draft(graph, key, state, library=library))
    except ValueError, KeyError, TypeError, RecursionError:
        pass
    return JsonResponse({"error": "That request could not be read."}, status=400)


def _popup(action: str, post, d: Draft) -> HttpResponse:
    if action == "apply":
        return JsonResponse(_apply(d, post))
    if action == "link_form":
        link = next((k for k in d.graph["links"] if k["id"] == post.get("link")), None)
        if link is None:
            raise KeyError("link")
        return HttpResponse(_link_form(d, link))
    node = next((n for n in d.graph["nodes"] if n["id"] == post.get("node")), None)
    if node is None:
        raise KeyError("node")
    if post.get("mode") == "connect":
        return HttpResponse(_connect_form(d, node))
    values = json.loads(post["values"]) if post.get("values") else None
    return HttpResponse(_node_form(d, node, values if isinstance(values, dict) else None))
