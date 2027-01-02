"""What the Scoring graph editor offers on an ``assessed`` or ``competition`` node's pick list, and
what an ``assessed`` node takes from its pick: names, never ids.

The hooks of the rule graph editor (``field_choices``, ``after_apply``) call these; the values are
part keys (``document:<pk>``, ``interview:<pk>``, ``stage:<pk>``, ``gameplay``).
"""

from __future__ import annotations

from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from core.web.widgets import PickGroup
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE
from documents.graphs.parts import (
    DOCUMENT,
    INTERVIEW,
    parts_of,
    question_rows,
)
from documents.models import Document
from interviews.models import Interview


def _pick(node) -> str:
    """The node's ``part`` setting; a posted value that is not a string is no pick."""
    part = node["settings"].get("part")
    return part if isinstance(part, str) else ""


def _used(graph, node) -> set[str]:
    """The picks of the other nodes of the node's type."""
    return {_pick(n) for n in graph["nodes"] if n["type"] == node["type"] and n["id"] != node["id"]}


def _label(name, key, counting, used) -> str:
    if key in used:
        text = (
            _("%(name)s (in the graph)")
            if counting
            else _("%(name)s (not counting) (in the graph)")
        )
    else:
        text = "%(name)s" if counting else _("%(name)s (not counting)")
    return text % {"name": name}


def none_option(node) -> tuple[str, str]:
    """The "None" option: a node set to nothing, or still naming a role or a template the league
    has no part for (it links by itself once the league has one). Its value is what the node
    stores, so Apply on an unlinked node keeps it waiting for its document."""
    stored = _pick(node)
    waiting = ROLE.match(stored) or TEMPLATE_ROLE.match(stored)
    return (stored if waiting else "", pgettext("nothing picked in a list", "None"))


def _removed(node, known) -> list[tuple[str, str]]:
    """The stored pick as an option when the league no longer has it, so the pop-up still shows
    it and nothing is cleared silently."""
    stored = _pick(node)
    if not stored or stored in known or ROLE.match(stored) or TEMPLATE_ROLE.match(stored):
        return []
    name = node.get("label") or stored
    return [(stored, _("%(name)s (removed from the league)") % {"name": name})]


def items_of(league) -> dict[str, object]:
    """``{part key: Document or Interview}`` of every document and interview of the league."""
    found = {f"document:{d.pk}": d for d in Document.objects.filter(league=league).order_by("name")}
    found |= {
        f"interview:{i.pk}": i for i in Interview.objects.filter(league=league).order_by("name")
    }
    return found


def name_of(item) -> str:
    return item.name or f"{type(item).__name__} {item.pk}"


def assessed_choices(league, node, graph) -> list:
    """Documents, then interviews, as grouped options; an item that does not count says so, one
    another node already stands for says so; a stored pick the league lost shows first."""
    counting = {p.key for p in parts_of(league)}
    used = _used(graph, node)
    items = items_of(league)
    groups = []
    for title, prefix in ((_("Documents"), "document:"), (_("Interviews"), "interview:")):
        options = [
            (key, _label(name_of(item), key, key in counting, used))
            for key, item in items.items()
            if key.startswith(prefix)
        ]
        if options:
            groups.append((PickGroup(title), options))
    return [none_option(node), *_removed(node, items), *groups]


def competition_choices(league, node, graph) -> list:
    """The league's run stages and Technical Challenge (Rescue) or the gameplay place (Soccer)."""
    parts = [p for p in parts_of(league) if p.kind not in (DOCUMENT, INTERVIEW)]
    used = _used(graph, node)
    options = [(p.key, _label(p.shown, p.key, True, used)) for p in parts]
    return [none_option(node), *_removed(node, {p.key for p in parts}), *options]


def apply_pick(league, node, graph, before) -> list[str]:
    """After an ``assessed`` node's pick changed: its questions come from the picked rubric, its name
    from the item (when it had the previous pick's name or none), and wires on question ports the
    new rubric does not have are dropped. Returns the sentences to tell the host."""
    part, previous = _pick(node), _pick(before)
    if part == previous:
        return []
    items = items_of(league)
    item = items.get(part)
    node["settings"]["questions"] = question_rows(item) if item is not None else []
    old = items.get(previous)
    if item is not None and node.get("label", "") in ("", name_of(old) if old else ""):
        node["label"] = name_of(item)
    keep = {f"q.{q['key']}" for q in node["settings"]["questions"]}
    stale = [
        link
        for link in graph["links"]
        if (link["from"]["node"] == node["id"] and link["from"]["port"].startswith("q."))
        and link["from"]["port"] not in keep
    ]
    for link in stale:
        graph["links"].remove(link)
    if not stale:
        return []
    return [
        ngettext(
            "Removed %(count)s wire from questions the new rubric does not have.",
            "Removed %(count)s wires from questions the new rubric does not have.",
            len(stale),
        )
        % {"count": len(stale)}
    ]
