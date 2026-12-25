"""Naming a document or interview of a site library graph by its template.

A site graph has no league, so it cannot name a league's document by pk. Its ``assessed`` node holds
``document#<uid>`` (or ``interview#<uid>``): the stable ``uid`` of a site template, picked from the
site library. A tournament copy of the template keeps that ``uid`` and a document made from the
copy reaches it through its type, so when a league starts from the graph (``documents.graphs.adopt``)
the node is bound to the league's document made from that template. ``document#1`` (the league's
first document, whichever it is) still works for graphs that do not care.

This module finds what a league made from a template, and says which nodes name no template or one
the league has no single document of. The pick list is in ``documents.graphs.choices``.
"""

from collections import Counter

from core.rule_graph.check import Problem
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE
from documents.graphs.parts import DOCUMENT, INTERVIEW, ITEMS, picked
from documents.models import Document, DocumentType
from interviews.models import Interview, InterviewTemplate

KIND_NAMES = {DOCUMENT: "document", INTERVIEW: "interview"}


def made_from(league) -> dict[tuple[str, str], list]:
    """``{(kind, template uid): [the league's documents or interviews made from it]}``, every one
    of them, counting or not."""
    out: dict = {}
    for document in Document.objects.filter(league=league, type__isnull=False).select_related(
        "type"
    ):
        out.setdefault((DOCUMENT, str(document.type.uid)), []).append(document)
    for interview in Interview.objects.filter(league=league, template__isnull=False).select_related(
        "template"
    ):
        out.setdefault((INTERVIEW, str(interview.template.uid)), []).append(interview)
    return out


def site_templates(kind):
    return (DocumentType if kind == DOCUMENT else InterviewTemplate).objects.filter(
        tournament__isnull=True
    )


def template_name(kind, uid, fallback) -> str:
    row = site_templates(kind).filter(uid=uid).first()
    return row.name if row else fallback


def library_problems(graph) -> list[Problem]:
    """Notes about the document nodes of a site graph that name neither a position nor a template
    of the site library (hand-filled text, or a template since deleted)."""
    problems = []
    known = {
        str(uid)
        for kind in KIND_NAMES
        for uid in site_templates(kind).values_list("uid", flat=True)
    }
    named: dict = {}
    for node in graph["nodes"]:
        part = picked(node)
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


def unlinked_problems(graph, league, parts) -> list[Problem]:
    """Errors for the document, interview and competition nodes of a league's graph that are not
    linked to a part of the league: set to None, naming a position the league has no part for, or
    naming a template it has no single counting document of. ``parts``: ``parts_of(league)``. The node stays; it adds 0 points for
    every team and never stops the ranking or a Save. Making the document links it the next time
    the graph is read."""
    made = made_from(league)
    counting = {(p.kind, p.item.pk) for p in parts if p.judged}
    named = Counter(picked(n) for n in graph["nodes"] if n["type"] in ITEMS)
    problems = []
    for node in graph["nodes"]:
        if node["type"] not in ITEMS:
            continue
        code, what, fix = _why(node, picked(node), made, counting, named)
        if not code:
            continue
        message = (
            f"“{node.get('label') or node['id']}” is not linked to anything in this league. "
            f"{what} {fix} Until then it adds 0 points for every team."
        )
        problems.append(Problem("error", code, message, nodes=[node["id"]], blocking=False))
    return problems
