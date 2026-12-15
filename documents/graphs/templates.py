"""Naming a document or interview of a site library graph by its template.

A site graph has no league, so it cannot name a league's document by pk. Its ``assessed`` node holds
``document#<uid>`` (or ``interview#<uid>``): the stable ``uid`` of a site template, picked from the
site library. A tournament copy of the template keeps that ``uid`` and a document made from the
copy reaches it through its type, so when a league starts from the graph (``documents.graphs.adopt``)
the node is bound to the league's document made from that template. ``document#1`` (the league's
first document, whichever it is) still works for graphs that do not care.

This module holds the pick list of the site editor and the notes about nodes that name no template
or a template the league has no single document of.
"""

import re

from core.league_catalog import BY_KEY
from core.rule_graph.check import Problem
from core.rule_graph.fields import flat_choices
from core.web.widgets import PickGroup
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE
from documents.graphs.parts import DOCUMENT, INTERVIEW, parts_of
from documents.models import Document, DocumentType
from interviews.models import Interview, InterviewTemplate

NOT_IN_LIBRARY = " (not in the site library)"
IN_GRAPH = " (in the graph)"
#: The positions a site graph can name besides templates: the league's n-th document or interview.
POSITIONS = ("document#1", "document#2", "document#3", "interview#1")
PLACEHOLDER = re.compile(r"^(Document|Interview)( \d+)?$")
KIND_NAMES = {DOCUMENT: "document", INTERVIEW: "interview"}


def uid_of(item) -> str | None:
    """The uid of the template a league's Document or Interview was made from, or ``None``."""
    template = item.template if isinstance(item, Interview) else item.type
    return str(template.uid) if template is not None else None


def _site_templates(kind):
    return (DocumentType if kind == DOCUMENT else InterviewTemplate).objects.filter(
        tournament__isnull=True
    )


def _template_name(kind, uid, fallback) -> str:
    row = _site_templates(kind).filter(uid=uid).first()
    return row.name if row else fallback


def _part(node) -> str:
    part = node["settings"].get("part")
    return part if isinstance(part, str) else ""


def library_choices(item, node, graph) -> list:
    """The pick list of a site graph's ``assessed`` node: the site library's document templates,
    then interview templates (those for the graph's sport or for everyone), then positions in the
    league. A stored pick the list lacks shows first, so nothing is cleared silently."""
    entry = BY_KEY.get(item.league_kind)
    used = {_part(n) for n in graph["nodes"] if n["type"] == "assessed" and n["id"] != node["id"]}
    stored = _part(node)
    groups = []
    for title, kind in (("Document templates", DOCUMENT), ("Interview templates", INTERVIEW)):
        rows = _site_templates(kind).order_by("name", "year", "pk")
        if entry is not None:
            rows = rows.filter(audience__in=["", entry.league_type])
        options = []
        for row in rows:
            key = f"{kind}#{row.uid}"
            year = getattr(row, "year", None)  # interview templates have none
            label = f"{row.name} ({year})" if year else row.name
            options.append((key, label + (IN_GRAPH if key in used else "")))
        if options:
            groups.append((PickGroup(title), options))
    positions = [*POSITIONS, *([stored] if ROLE.match(stored) and stored not in POSITIONS else [])]
    groups.append(
        (PickGroup("By position in the league"), [(r, _position_label(r, used)) for r in positions])
    )
    known = set(flat_choices(groups))
    return [
        *([] if not stored or stored in known else [(stored, stored + NOT_IN_LIBRARY)]),
        *groups,
    ]


def _position_label(role, used) -> str:
    kind, number = role.split("#")
    return f"{kind.capitalize()} {number}, whichever the league has" + (
        IN_GRAPH if role in used else ""
    )


def apply_library_pick(node, graph, before) -> list[str]:
    """After a site graph's ``assessed`` node got a template: its name (and the chain's names that
    carry it) follows the template when it was empty, a placeholder (``Document 1``) or the previous
    template's name."""
    pick, previous = _part(node), _part(before)
    match = TEMPLATE_ROLE.match(pick)
    if pick == previous or not match:
        return []
    name = _template_name(match[1], match[2], "")
    old_match = TEMPLATE_ROLE.match(previous)
    old_name = _template_name(old_match[1], old_match[2], "") if old_match else ""
    old = before.get("label", "")
    if not name or not (old in ("", old_name) or PLACEHOLDER.match(old)):
        return []
    prefix = node["id"].removesuffix("_item")
    for other in graph["nodes"]:
        if old and (other is node or other["id"].startswith(prefix + "_")):
            other["label"] = other["label"].replace(old, name)
    node["label"] = name
    return []


def library_problems(graph) -> list[Problem]:
    """Notes about the document nodes of a site graph that name neither a position nor a template
    of the site library (hand-filled text, or a template since deleted)."""
    problems = []
    known = {
        str(uid)
        for model in (DocumentType, InterviewTemplate)
        for uid in model.objects.filter(tournament__isnull=True).values_list("uid", flat=True)
    }
    for node in graph["nodes"]:
        part = _part(node)
        if node["type"] != "assessed" or not part or ROLE.match(part):
            continue
        match = TEMPLATE_ROLE.match(part)
        if match and match[2] in known:
            continue
        what = "a template that is no longer in the site library" if match else f"“{part}”"
        problems.append(
            Problem(
                "note",
                "template-unknown",
                f"“{node.get('label') or node['id']}” names {what}: pick a template, so a league "
                "can find its document.",
                nodes=[node["id"]],
            )
        )
    return problems


def _items(league, kind, uid):
    """The league's documents (or interviews) made from the template ``uid``."""
    if kind == DOCUMENT:
        return list(Document.objects.filter(league=league, type__uid=uid).order_by("order", "pk"))
    return list(Interview.objects.filter(league=league, template__uid=uid).order_by("pk"))


def template_problems(definition, league) -> list[Problem]:
    """Notes about the template nodes of the library graph ``definition`` that a league cannot
    take: no document made from the template, several (none is taken: no silent wrong match), or
    one that does not count toward the ranking."""
    counting = {(p.kind, p.item.pk) for p in parts_of(league) if p.judged}
    problems = []
    seen = set()
    for node in definition["nodes"]:
        match = TEMPLATE_ROLE.match(_part(node)) if node["type"] == "assessed" else None
        if not match or match[0] in seen:
            continue
        seen.add(match[0])
        kind, uid = match[1], match[2]
        name = _template_name(kind, uid, node.get("label") or "a template")
        items = _items(league, kind, uid)
        label = KIND_NAMES[kind]
        if not items:
            code, message = (
                "template-none",
                f"The library graph scores “{name}”, but no {label} of this league is made from "
                "that template, so it is left out.",
            )
        elif len(items) > 1:
            code, message = (
                "template-several",
                f"{len(items)} {label}s of this league are made from “{name}” "
                f"({', '.join(i.name for i in items)}), so none is taken for it.",
            )
        elif (kind, items[0].pk) not in counting:
            code, message = (
                "template-not-counting",
                f"“{items[0].name}” is made from “{name}” but does not count toward the ranking, "
                "so it is left out.",
            )
        else:
            continue
        problems.append(Problem("note", code, message))
    return problems
