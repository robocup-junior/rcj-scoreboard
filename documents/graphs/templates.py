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

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext

from core.league_catalog import BY_KEY
from core.rule_graph.check import Problem
from core.rule_graph.fields import flat_choices
from core.web.widgets import PickGroup
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE
from documents.graphs.parts import DOCUMENT, INTERVIEW, ITEMS, parts_of
from documents.models import Document, DocumentType
from interviews.models import Interview, InterviewTemplate

#: The positions a site graph can name besides templates: the league's n-th document or interview.
POSITIONS = ("document#1", "document#2", "document#3", "interview#1")
PLACEHOLDER = re.compile(r"^(Document|Interview)( \d+)?$")


def _marked(name, key, used) -> str:
    """An option's text; one another node already stands for says so."""
    return _("%(name)s (in the graph)") % {"name": name} if key in used else name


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
    for title, kind in (
        (_("Document templates"), DOCUMENT),
        (_("Interview templates"), INTERVIEW),
    ):
        rows = _site_templates(kind).order_by("name", "pk")
        if entry is not None:
            rows = rows.filter(audience__in=["", entry.league_type])
        options = []
        for row in rows:
            key = f"{kind}#{row.uid}"
            year = getattr(row, "year", None)  # interview templates have none
            label = f"{row.name} ({year})" if year else row.name
            options.append((key, _marked(label, key, used)))
        if options:
            groups.append((PickGroup(title), options))
    positions = [*POSITIONS, *([stored] if ROLE.match(stored) and stored not in POSITIONS else [])]
    groups.append(
        (
            PickGroup(_("By position in the league")),
            [(r, _position_label(r, used)) for r in positions],
        )
    )
    known = set(flat_choices(groups))
    return [
        ("", pgettext("nothing picked in a list", "None")),
        *(
            []
            if not stored or stored in known
            else [(stored, _("%(name)s (not in the pick list)") % {"name": stored})]
        ),
        *groups,
    ]


def _position_label(role, used) -> str:
    kind, number = role.split("#")
    text = _POSITION_NAMES[kind] % {"number": number}
    return _marked(text, role, used)


_POSITION_NAMES = {
    "run": gettext_lazy("Run %(number)s (by order in the league)"),
    "challenge": gettext_lazy("Challenge %(number)s (by order in the league)"),
    "document": gettext_lazy("Document %(number)s (by order in the league)"),
    "interview": gettext_lazy("Interview %(number)s (by order in the league)"),
}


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
        text = (
            _(
                "“%(name)s” names a template that is no longer in the site library: pick a template,"
                " so a league can find its document."
            )
            if match
            else _(
                "“%(name)s” names “%(part)s”: pick a template, so a league can find its document."
            )
        )
        problems.append(
            Problem(
                "note",
                "template-unknown",
                text % {"name": node.get("label") or node["id"], "part": part},
                nodes=[node["id"]],
            )
        )
    problems += [
        Problem(
            "note",
            "template-twice",
            _(
                "Several nodes name the same template: a league cannot tell them apart, so give each"
                " its own template."
            ),
            nodes=ids,
        )
        for ids in named.values()
        if len(ids) > 1
    ]
    return problems


_NO_POSITION = {
    "run": gettext_lazy(
        "The league has no run stage number %(number)s that counts toward the ranking."
    ),
    "challenge": gettext_lazy(
        "The league has no Technical Challenge number %(number)s that counts toward the ranking."
    ),
    "document": gettext_lazy(
        "The league has no document number %(number)s that counts toward the ranking."
    ),
    "interview": gettext_lazy(
        "The league has no interview number %(number)s that counts toward the ranking."
    ),
}
_NONE_MADE = {
    DOCUMENT: gettext_lazy("No document of this league is made from “%(template)s”."),
    INTERVIEW: gettext_lazy("No interview of this league is made from “%(template)s”."),
}
_SEVERAL_MADE = {
    DOCUMENT: gettext_lazy(
        "%(count)s documents of this league are made from “%(template)s” (%(names)s), so none is"
        " linked."
    ),
    INTERVIEW: gettext_lazy(
        "%(count)s interviews of this league are made from “%(template)s” (%(names)s), so none is"
        " linked."
    ),
}


def _why(node, part, made, counting, named) -> tuple[str, str, str]:
    """``(code, what, how to fix)`` for a node that is not linked to a part of the league, or
    ``("", "", "")`` when it is (or needs nothing)."""
    label = node.get("label") or node["id"]
    if not part:
        return (
            "unlinked-none",
            _("It is set to None."),
            _("Pick one in its pop-up, or delete the node."),
        )
    if match := ROLE.match(part):
        return (
            "unlinked-position",
            _NO_POSITION[match[1]] % {"number": int(match[2])},
            _("Add one, or delete “%(name)s”.") % {"name": label},
        )
    if not (match := TEMPLATE_ROLE.match(part)):
        return "", "", ""
    kind, uid = match[1], match[2]
    name = template_name(kind, uid, label)
    items = made.get((kind, uid), [])
    if named[part] > 1:
        return (
            "template-twice",
            _("Another node names “%(template)s” too, so neither is linked.") % {"template": name},
            _("Give each its own template, or delete one."),
        )
    if not items:
        return (
            "template-none",
            _NONE_MADE[kind] % {"template": name},
            _("Add one from that template to link this node, or delete the node."),
        )
    if len(items) > 1:
        names = ", ".join(i.name for i in items)
        return (
            "template-several",
            _SEVERAL_MADE[kind] % {"count": len(items), "template": name, "names": names},
            _("Keep one, or delete this node."),
        )
    if (kind, items[0].pk) not in counting:
        return (
            "template-not-counting",
            _("“%(item)s” is made from “%(template)s” but does not count toward the ranking.")
            % {"item": items[0].name, "template": name},
            _("Make it count, or delete this node."),
        )
    return "", "", ""


def unlinked_problems(graph, league) -> list[Problem]:
    """Errors for the document, interview and competition nodes of a league's graph that are not
    linked to a part of the league: set to None, naming a position the league has no part for, or
    naming a template it has no single counting document of. The node stays; it adds 0 points for
    every team and never stops the ranking or a Save. Making the document links it the next time
    the graph is read."""
    made = made_from(league)
    counting = {(p.kind, p.item.pk) for p in parts_of(league) if p.judged}
    named = Counter(_part(n) for n in graph["nodes"] if n["type"] in ITEMS)
    problems = []
    for node in graph["nodes"]:
        if node["type"] not in ITEMS:
            continue
        code, what, fix = _why(node, _part(node), made, counting, named)
        if not code:
            continue
        message = _(
            "“%(name)s” is not linked to anything in this league. %(reason)s %(fix)s Until then it"
            " adds 0 points for every team."
        ) % {"name": node.get("label") or node["id"], "reason": what, "fix": fix}
        problems.append(Problem("error", code, message, nodes=[node["id"]], blocking=False))
    return problems
