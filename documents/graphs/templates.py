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
from collections import Counter

from core.league_catalog import BY_KEY
from core.rule_graph.check import Problem
from core.rule_graph.fields import flat_choices
from core.web.widgets import PickGroup
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE
from documents.graphs.parts import DOCUMENT, INTERVIEW, ITEMS, parts_of
from documents.models import Document, DocumentType
from interviews.models import Interview, InterviewTemplate

NOT_IN_LIST = " (not in the pick list)"
NONE = "None"
IN_GRAPH = " (in the graph)"
#: The positions a site graph can name besides templates: the league's n-th document or interview.
POSITIONS = ("document#1", "document#2", "document#3", "interview#1")
PLACEHOLDER = re.compile(r"^(Document|Interview)( \d+)?$")
KIND_NAMES = {DOCUMENT: "document", INTERVIEW: "interview"}


def made_from(league, documents=None, interviews=None) -> dict[tuple[str, str], list]:
    """``{(kind, template uid): [the league's documents or interviews made from it]}``, every one
    of them, counting or not. ``documents`` and ``interviews``: every one of the league, on or
    off, in the models' own order and with ``type`` / ``template`` selected, when the caller
    already has them (saves the queries)."""
    if documents is None:
        documents = Document.objects.filter(league=league, type__isnull=False).select_related(
            "type"
        )
    if interviews is None:
        interviews = Interview.objects.filter(league=league, template__isnull=False).select_related(
            "template"
        )
    out: dict = {}
    for document in documents:
        if document.type_id is not None:
            out.setdefault((DOCUMENT, str(document.type.uid)), []).append(document)
    for interview in interviews:
        if interview.template_id is not None:
            out.setdefault((INTERVIEW, str(interview.template.uid)), []).append(interview)
    return out


def _site_templates(kind):
    return (DocumentType if kind == DOCUMENT else InterviewTemplate).objects.filter(
        tournament__isnull=True
    )


def template_name(kind, uid, fallback) -> str:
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
        rows = _site_templates(kind).order_by("name", "pk")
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
        ("", NONE),
        *([] if not stored or stored in known else [(stored, stored + NOT_IN_LIST)]),
        *groups,
    ]


def _position_label(role, used) -> str:
    kind, number = role.split("#")
    return f"{kind.capitalize()} {number} (by order in the league)" + (
        IN_GRAPH if role in used else ""
    )


def apply_library_pick(node, graph, before) -> list[str]:
    """After a site graph's ``assessed`` node got a template: its name follows the template when it
    was empty, a placeholder (``Document 1``) or the previous template's name. (The editor takes
    only the node back from an Apply, so the chain's other names are left; adoption renames them.)"""
    pick, previous = _part(node), _part(before)
    match = TEMPLATE_ROLE.match(pick)
    if pick == previous or not match:
        return []
    name = template_name(match[1], match[2], "")
    old_match = TEMPLATE_ROLE.match(previous)
    old_name = template_name(old_match[1], old_match[2], "") if old_match else ""
    old = before.get("label", "")
    if name and (old in ("", old_name) or PLACEHOLDER.match(old)):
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
    named: dict = {}
    for node in graph["nodes"]:
        part = _part(node)
        if node["type"] != "assessed" or not part or ROLE.match(part):
            continue
        match = TEMPLATE_ROLE.match(part)
        if match and match[2] in known:
            named.setdefault(part, []).append(node["id"])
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
    problems += [
        Problem(
            "note",
            "template-twice",
            "Several nodes name the same template: a league cannot tell them apart, so give "
            "each its own template.",
            nodes=ids,
        )
        for ids in named.values()
        if len(ids) > 1
    ]
    return problems


ROLE_WORDS = {
    "run": "run stage",
    "challenge": "Technical Challenge",
    "document": "document",
    "interview": "interview",
}


def _why(node, part, made, counting, named) -> tuple[str, str, str]:
    """``(code, what, how to fix)`` for a node that is not linked to a part of the league, or
    ``("", "", "")`` when it is (or needs nothing)."""
    label = node.get("label") or node["id"]
    if not part:
        return (
            "unlinked-none",
            "It is set to None.",
            "Pick one in its pop-up, or delete the node.",
        )
    if match := ROLE.match(part):
        number = int(match[2])
        word = ROLE_WORDS[match[1]]
        return (
            "unlinked-position",
            f"The league has no {word} number {number} that counts toward the ranking.",
            f"Add one, or delete “{label}”.",
        )
    if not (match := TEMPLATE_ROLE.match(part)):
        return "", "", ""
    kind, uid = match[1], match[2]
    name = template_name(kind, uid, label)
    items = made.get((kind, uid), [])
    word = KIND_NAMES[kind]
    if named[part] > 1:
        return (
            "template-twice",
            f"Another node names “{name}” too, so neither is linked.",
            ("Give each its own template, or delete one."),
        )
    if not items:
        return (
            "template-none",
            f"No {word} of this league is made from “{name}”.",
            "Add one from that template to link this node, or delete the node.",
        )
    if len(items) > 1:
        names = ", ".join(i.name for i in items)
        return (
            "template-several",
            f"{len(items)} {word}s of this league are made from “{name}” ({names}), so none is linked.",
            "Keep one, or delete this node.",
        )
    if (kind, items[0].pk) not in counting:
        return (
            "template-not-counting",
            f"“{items[0].name}” is made from “{name}” but does not count toward the ranking.",
            "Make it count, or delete this node.",
        )
    return "", "", ""


def unlinked_problems(graph, league, parts=None, made=None) -> list[Problem]:
    """Errors for the document, interview and competition nodes of a league's graph that are not
    linked to a part of the league: set to None, naming a position the league has no part for, or
    naming a template it has no single counting document of. The node stays; it adds 0 points for
    every team and never stops the ranking or a Save. Making the document links it the next time
    the graph is read. ``parts``: the league's ``parts_of``, and ``made``: its ``made_from``,
    when the caller has read them."""
    made = made if made is not None else made_from(league)
    parts = parts if parts is not None else parts_of(league)
    counting = {(p.kind, p.item.pk) for p in parts if p.judged}
    named = Counter(_part(n) for n in graph["nodes"] if n["type"] in ITEMS)
    problems = []
    for node in graph["nodes"]:
        if node["type"] not in ITEMS:
            continue
        code, what, fix = _why(node, _part(node), made, counting, named)
        if not code:
            continue
        message = (
            f"“{node.get('label') or node['id']}” is not linked to anything in this league. "
            f"{what} {fix} Until then it adds 0 points for every team."
        )
        problems.append(Problem("error", code, message, nodes=[node["id"]], blocking=False))
    return problems
