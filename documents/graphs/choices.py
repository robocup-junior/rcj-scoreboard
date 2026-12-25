"""What the Scoring graph editor offers on an ``assessed`` or ``competition`` node's pick list, and
what an ``assessed`` node takes from its pick: names, never ids.

The hooks of the rule graph editor (``field_choices``, ``after_apply``) call these; the values are
part keys (``document:<pk>``, ``interview:<pk>``, ``stage:<pk>``, ``gameplay``), or on a site
graph a template (``documents.graphs.templates``) or a position (``document#1``).
"""

import re

from core.league_catalog import BY_KEY
from core.rule_graph.fields import flat_choices
from core.web.widgets import PickGroup
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE, names_role
from documents.graphs.parts import DOCUMENT, INTERVIEW, picked, question_rows
from documents.graphs.templates import site_templates, template_name
from documents.models import Document
from interviews.models import Interview

REMOVED = " (removed from the league)"
NOT_COUNTING = " (not counting)"
IN_GRAPH = " (in the graph)"
NOT_IN_LIST = " (not in the pick list)"
NONE = "None"
#: The positions a site graph can name besides templates: the league's n-th document or interview.
POSITIONS = ("document#1", "document#2", "document#3", "interview#1")
PLACEHOLDER = re.compile(r"^(Document|Interview)( \d+)?$")


def _used(graph, node) -> set[str]:
    """The picks of the other nodes of the node's type."""
    return {
        picked(n) for n in graph["nodes"] if n["type"] == node["type"] and n["id"] != node["id"]
    }


def _label(name, key, used, *, counting=True) -> str:
    return name + ("" if counting else NOT_COUNTING) + (IN_GRAPH if key in used else "")


def none_option(node) -> tuple[str, str]:
    """The "None" option: a node set to nothing, or still naming a role or a template the league
    has no part for (it links by itself once the league has one). Its value is what the node
    stores, so Apply on an unlinked node keeps it waiting for its document."""
    stored = picked(node)
    return (stored if names_role(stored) else "", NONE)


def _removed(node, known) -> list[tuple[str, str]]:
    """The stored pick as an option when the league no longer has it, so the pop-up still shows
    it and nothing is cleared silently."""
    stored = picked(node)
    if not stored or stored in known or names_role(stored):
        return []
    return [(stored, f"{node.get('label') or stored}{REMOVED}")]


def items_of(league) -> dict[str, object]:
    """``{part key: Document or Interview}`` of every document and interview of the league."""
    found = {f"document:{d.pk}": d for d in Document.objects.filter(league=league).order_by("name")}
    found |= {
        f"interview:{i.pk}": i for i in Interview.objects.filter(league=league).order_by("name")
    }
    return found


def name_of(item) -> str:
    return item.name or f"{type(item).__name__} {item.pk}"


def assessed_choices(league, node, graph, parts) -> list:
    """Documents, then interviews, as grouped options; an item that does not count says so, one
    another node already stands for says so; a stored pick the league lost shows first."""
    counting = {p.key for p in parts}
    used = _used(graph, node)
    items = items_of(league)
    groups = []
    for title, prefix in (("Documents", "document:"), ("Interviews", "interview:")):
        options = [
            (key, _label(name_of(item), key, used, counting=key in counting))
            for key, item in items.items()
            if key.startswith(prefix)
        ]
        if options:
            groups.append((PickGroup(title), options))
    return [none_option(node), *_removed(node, items), *groups]


def competition_choices(node, graph, parts) -> list:
    """The league's run stages and Technical Challenge (Rescue) or the gameplay place (Soccer)."""
    parts = [p for p in parts if not p.judged]
    used = _used(graph, node)
    options = [(p.key, _label(p.label, p.key, used)) for p in parts]
    return [none_option(node), *_removed(node, {p.key for p in parts}), *options]


def apply_pick(league, node, graph, before) -> list[str]:
    """After an ``assessed`` node's pick changed: its questions come from the picked rubric, its name
    from the item (when it had the previous pick's name or none), and wires on question ports the
    new rubric does not have are dropped. Returns the sentences to tell the host."""
    part, previous = picked(node), picked(before)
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
    count = len(stale)
    return [
        f"Removed {count} wire{'s' if count != 1 else ''} from questions the new rubric does not have."
    ]


def library_choices(item, node, graph) -> list:
    """The pick list of a site graph's ``assessed`` node: the site library's document templates,
    then interview templates (those for the graph's sport or for everyone), then positions in the
    league. A stored pick the list lacks shows first, so nothing is cleared silently."""
    entry = BY_KEY.get(item.league_kind)
    used = _used(graph, node)
    stored = picked(node)
    groups = []
    for title, kind in (("Document templates", DOCUMENT), ("Interview templates", INTERVIEW)):
        rows = site_templates(kind).order_by("name", "pk")
        if entry is not None:
            rows = rows.filter(audience__in=["", entry.league_type])
        options = []
        for row in rows:
            key = f"{kind}#{row.uid}"
            year = getattr(row, "year", None)  # interview templates have none
            label = f"{row.name} ({year})" if year else row.name
            options.append((key, _label(label, key, used)))
        if options:
            groups.append((PickGroup(title), options))
    positions = [*POSITIONS, *([stored] if ROLE.match(stored) and stored not in POSITIONS else [])]
    groups.append(
        (PickGroup("By position in the league"), [(r, _position_label(r, used)) for r in positions])
    )
    known = set(flat_choices(groups))
    return [
        ("", NONE),
        *([] if not stored or stored in known else [(stored, stored + NOT_IN_LIST)]),
        *groups,
    ]


def _position_label(role, used) -> str:
    kind, number = role.split("#")
    return _label(f"{kind.capitalize()} {number} (by order in the league)", role, used)


def apply_library_pick(node, before) -> None:
    """After a site graph's ``assessed`` node got a template: its name follows the template when it
    was empty, a placeholder (``Document 1``) or the previous template's name. (The editor takes
    only the node back from an Apply, so the chain's other names are left; adoption renames them.)"""
    pick, previous = picked(node), picked(before)
    match = TEMPLATE_ROLE.match(pick)
    if pick == previous or not match:
        return
    name = template_name(match[1], match[2], "")
    old_match = TEMPLATE_ROLE.match(previous)
    old_name = template_name(old_match[1], old_match[2], "") if old_match else ""
    old = before.get("label", "")
    if name and (old in ("", old_name) or PLACEHOLDER.match(old)):
        node["label"] = name
