"""The rule graph editor's page and its actions.

``EditorMixin`` serves every page that edits one graph (a Rescue rule set, a scoring graph); the
page supplies the item (``rule_set()``: a row with ``definition``, ``name``, ``notes``, ``is_library``)
and the hooks below. The browser keeps the draft
graph and posts it with every action; the server owns every rule (check, wiring, reading a
pop-up's values), and nothing reaches the stored rules until ``save``. Actions, decided by the
posted ``action``: ``check``, ``node_form``, ``link_form``, ``apply``, ``connect``, ``save``,
``try``. A posted ``graph`` that is not today's version (``graph_model.VERSION``), or is oversized, or
garbled is a 400 with one sentence and stores nothing. ``save`` also needs the
``base_hash`` the page was opened with: another editor's save in between refuses it.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import math

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render

from core.concurrency import token_matches
from core.rule_graph import changes as graph_changes
from core.rule_graph import editor_forms
from core.rule_graph import model as graph_model
from core.rule_graph.catalogue import (
    NODE_TYPES,
    can_connect,
    describe,
    drop_vanished_links,
    link_kinds,
    ports_of,
)
from core.rule_graph.check import Problem, analyse, errors, port_kinds
from core.rule_graph.dryrun import graph_analysis
from core.rule_graph.evaluate import can_be_listed
from core.rule_graph.fields import read_settings
from core.rule_graph.model import content_hash
from core.rule_graph.summary import summaries_json, type_lines_json
from core.rule_graph.units import MAX_ROWS
from core.web.nav import safe_next_url

MAX_CHARS = 1_000_000
MAX_NODES = 400
MAX_LINKS = 1200
MAX_DEPTH = 16  # a graph is about eight levels deep; deeper is junk
SUMMARY_LINES = 25
CHANGE_LINES = 12
ACTIONS = ("check", "node_form", "link_form", "apply", "connect", "save", "try")


class Garbled(Exception):
    """The posted graph cannot be read; the message is the sentence shown."""


def _too_deep(data) -> bool:
    stack = [(data, 0)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, dict | list):
            if depth >= MAX_DEPTH:
                return True
            stack.extend(
                (v, depth + 1) for v in (value.values() if isinstance(value, dict) else value)
            )
    return False


def _no_constant(name):
    raise ValueError(name)  # NaN and Infinity are not JSON


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)  # 1e400 reads as infinity
    return value


def read_posted(raw, scope: str, name: str) -> dict:
    """The graph the browser posted, as a dict this editor can work on, or ``Garbled``."""
    if not isinstance(raw, str) or not raw.strip():
        raise Garbled("The graph was not sent. Reload the editor and try again.")
    if len(raw) > MAX_CHARS:
        raise Garbled("This rule graph is too large to save.")
    try:
        data = json.loads(raw, parse_constant=_no_constant, parse_float=_finite_float)
    except ValueError, RecursionError:
        raise Garbled("The graph could not be read. Reload the editor and try again.") from None
    if _too_deep(data):
        raise Garbled("The graph is nested too deeply to be a rule graph.")
    # The page always posts today's version; any other is refused before any real work.
    if not isinstance(data, dict) or data.get("version") != graph_model.VERSION:
        raise Garbled(
            f"This editor works on version {graph_model.VERSION} rule graphs. Reload the page."
        )
    nodes, links = data.get("nodes"), data.get("links")
    if not isinstance(nodes, list) or not isinstance(links, list):
        raise Garbled("The rule graph's nodes and links must be lists.")
    if len(nodes) > MAX_NODES or len(links) > MAX_LINKS:
        raise Garbled(f"A rule graph can have at most {MAX_NODES} nodes and {MAX_LINKS} links.")
    for n in nodes:
        settings = n.get("settings") if isinstance(n, dict) else None
        fields = settings.get("fields") if isinstance(settings, dict) else None
        if isinstance(fields, list) and len(fields) > MAX_ROWS:
            raise Garbled(f"A List can have at most {MAX_ROWS} fields.")
    try:
        graph = graph_model.read(data)
    except graph_model.GraphFormatError as error:
        raise Garbled(str(error)) from None
    graph["league"] = scope  # a draft cannot move a graph to another league or kind
    if not isinstance(graph.get("name"), str):
        graph["name"] = name
    return graph


def ports_json(graph: dict, rows: list[str], allowed: tuple[str, ...]) -> dict:
    """``{node id: [port as dict]}`` for every node, so the browser can type a new link. Each port carries
    the ``kinds`` of link it can still take or give (``check.port_kinds``); ``rows`` are the row nodes and
    ``allowed`` the kinds the editor's legend lists, which the ports are held to (a port left with none keeps
    its base kind)."""
    kinds = port_kinds(graph, rows, allowed)
    return {
        n["id"]: [
            {**dataclasses.asdict(p), "kinds": kinds.get(n["id"], {}).get(p.id, [p.type])}
            for p in ports_of(n)
        ]
        for n in graph["nodes"]
        if n["type"] in NODE_TYPES
    }


def _unticked(graph: dict) -> dict:
    nodes = [{k: v for k, v in n.items() if k != graph_model.SHOW} for n in graph["nodes"]]
    return {**graph, "nodes": nodes}


def _edit_token(definition) -> str:
    """What a Save compares: the rules and the display ticks, which the content hash leaves out, so
    two editors cannot undo each other's ticks."""
    digest = content_hash(definition)
    ticked = graph_model.shown_nodes(definition)
    return content_hash([digest, sorted(ticked)]) if ticked else digest


def _wires(count: int) -> str:
    return f"{count} wire{'' if count == 1 else 's'}"


def _problem_line(problem: Problem) -> dict:
    node = problem.nodes[0] if problem.nodes else ""
    return {
        "text": problem.message,
        "node": node,
        "link": problem.links[0] if problem.links else "",
        "field": problem.field,
    }


class EditorMixin:
    """One rule set as a graph: the page, and the actions the page's script posts."""

    template_name = "rule_graph/editor.html"
    can_try = False
    #: Whether the page has the Problems card under the canvas. A site library editor has none: the
    #: nodes carry their problems and a refused Save lists the ones that stop it.
    problem_card = True
    #: Further posted actions of a page: each is a ``do_<name>(request, item, graph)`` method.
    extra_actions: tuple[str, ...] = ()

    def rule_set(self):
        raise NotImplementedError

    # ---- hooks a page overrides ------------------------------------------------------------

    def scope_of(self, item) -> str:
        """What the graph is for (``graph["league"]``): decides which node types it may hold."""
        return item.league_type

    def problems_of(self, item, graph) -> list[Problem]:
        """Every problem of ``graph``: the graph check, plus what only the page knows."""
        found, rows = graph_analysis(graph)
        self._rows = (graph, rows)  # the editor draws Rows links from the same walk
        return found

    def reads_score_ticks(self, item) -> bool:
        """Whether something reads the "display this score" ticks of ``item``'s graph."""
        return False

    def rows_of(self, graph) -> list[str]:
        """The row nodes of ``graph``, from the last ``problems_of`` of this very graph in this request."""
        done = getattr(self, "_rows", None)
        return done[1] if done and done[0] is graph else analyse(graph)[1]

    def field_choices(self, rule_set, node, graph) -> dict | None:
        """``{field key: grouped select choices}`` for ``node``'s pop-up (read from the DRAFT ``graph``):
        today the ``part`` of an ``assessed`` or ``competition`` node. ``None``: plain fields."""
        return None

    def after_apply(self, rule_set, node, graph, before) -> list[str]:
        """Called after a node's pop-up values were stored in ``node`` (``before``: a copy of the node as
        it was). May change ``node`` and ``graph`` in place; returns sentences for the editor to show."""
        return []

    def used_by_names(self, item) -> list[str]:
        return []

    def copies_count(self, item) -> int:
        return item.copies.count() if item.is_library else 0

    def try_choices(self, item) -> list:
        return []

    def try_it(self, item, graph, run: str) -> dict | None:
        return None

    def saved_message(self) -> str:
        return "Saved."

    def list_url(self) -> str:
        raise NotImplementedError

    def back_url(self) -> str:
        """Where Cancel goes: the page the editor was opened from (``?next=``), else the list."""
        return safe_next_url(self.request) or self.list_url()

    @staticmethod
    def stored_graph(rule_set: object) -> dict | None:
        try:
            return graph_model.read(rule_set.definition)
        except graph_model.GraphFormatError:
            return None

    def get(self, request, *args, **kwargs):
        return self.page(self.rule_set())

    def post(self, request, *args, **kwargs):
        rule_set = self.rule_set()  # first: a stage or rule set that is not there is a 404
        action = request.POST.get("action", "")
        if action not in (*ACTIONS, *self.extra_actions):
            return HttpResponseBadRequest("Unknown action.")
        try:
            graph = read_posted(request.POST.get("graph"), self.scope_of(rule_set), rule_set.name)
        except Garbled as error:
            if action in ("save", "try"):
                return self.page(rule_set, status=400, page_errors=[str(error)])
            return JsonResponse({"error": str(error)}, status=400)
        return getattr(self, f"do_{action}")(request, rule_set, graph)

    # ---- the page -------------------------------------------------------------------------

    def page(
        self,
        rule_set,
        *,
        graph=None,
        found=None,
        status=200,
        tried=None,
        try_run="",
        page_errors=(),
        summary="Not saved",
        base_hash=None,
    ):
        """The editor showing ``graph`` (default: the stored rules) with its problems."""
        stored = self.stored_graph(rule_set)
        graph = graph or stored or graph_model.empty_graph(self.scope_of(rule_set), rule_set.name)
        baseline = stored or graph_model.empty_graph(self.scope_of(rule_set), rule_set.name)
        found = self.problems_of(rule_set, graph) if found is None else found
        found = sorted(found, key=lambda p: p.level != "error")
        rows = self.rows_of(graph)
        changes = graph_changes.sentences(baseline, graph)
        lines = [_problem_line(p) for p in found if p.level == "error"] if status == 400 else []
        ctx = self.get_context_data(
            rule_set=rule_set,
            old_format=stored is None,
            graph_text=json.dumps(graph, separators=(",", ":")),
            base_hash=_edit_token(rule_set.definition) if base_hash is None else base_hash,
            problems=[p.as_json() for p in found],
            problem_card=self.problem_card,
            rg_data={
                "palette": describe(self.scope_of(rule_set)),
                "problems": [p.as_json() for p in found],
                "ports": ports_json(graph, rows, link_kinds(self.scope_of(rule_set))),
                "rowNodes": rows,
                "summaries": summaries_json(graph),
                "typeLines": type_lines_json(graph),
            },
            changes=changes[:CHANGE_LINES],
            more_changes=max(0, len(changes) - CHANGE_LINES),
            summary_title=summary,
            summary_lines=lines[:SUMMARY_LINES],
            summary_more=max(0, len(lines) - SUMMARY_LINES),
            page_errors=list(page_errors),
            stale=status == 409,
            can_try=self.can_try,
            try_choices=self.try_choices(rule_set) if self.can_try else [],
            try_run=try_run,
            tried=tried,
            back_url=self.back_url(),
            next_url=safe_next_url(self.request),
            used_by=self.used_by_names(rule_set),
            copies=self.copies_count(rule_set),
        )
        return self.render_to_response(ctx, status=status)

    # ---- actions --------------------------------------------------------------------------

    def do_check(self, request, rule_set, graph):
        """Problems, ports, summaries and the changes saving would make. Never stores."""
        stored = self.stored_graph(rule_set) or graph_model.empty_graph(
            self.scope_of(rule_set), rule_set.name
        )
        found = self.problems_of(rule_set, graph)
        rows = self.rows_of(graph)
        return JsonResponse(
            {
                "problems": [p.as_json() for p in found],
                "ports": ports_json(graph, rows, link_kinds(self.scope_of(rule_set))),
                "row_nodes": rows,
                "summaries": summaries_json(graph),
                "type_lines": type_lines_json(graph),
                "changes": graph_changes.sentences(stored, graph),
            }
        )

    def do_node_form(self, request, rule_set, graph):
        node = graph_model.node(graph, request.POST.get("node"))
        if node is None:
            return JsonResponse({"error": "That node is not in the graph."}, status=400)
        if request.POST.get("mode") == "connect":
            return render(
                request,
                "rule_graph/_graph_connect_form.html",
                editor_forms.connect_popup(node, graph),
            )
        found = self.problems_of(rule_set, graph)
        popup = editor_forms.node_popup(
            node,
            graph,
            found,
            self.field_choices(rule_set, node, graph),
            show_tick=self.reads_score_ticks(rule_set) and can_be_listed(node, self.rows_of(graph)),
        )
        return render(request, "rule_graph/_graph_node_form.html", popup)

    def do_link_form(self, request, rule_set, graph):
        link = next((x for x in graph["links"] if x["id"] == request.POST.get("link")), None)
        if link is None:
            return JsonResponse({"error": "That link is not in the graph."}, status=400)
        return render(
            request,
            "rule_graph/_graph_link_form.html",
            editor_forms.link_popup(link, graph, self.problems_of(rule_set, graph)),
        )

    def do_apply(self, request, rule_set, graph):
        """Read a pop-up's typed ``values`` for a node or a link. Answers ``{"ok": true, "item"}`` or ``{"ok": false, "errors": {field: sentence}}``."""
        try:
            values = json.loads(request.POST.get("values", ""))
        except ValueError, RecursionError:
            values = None
        if not isinstance(values, dict):
            return JsonResponse({"error": "The values could not be read."}, status=400)
        if request.POST.get("link"):
            item = next((x for x in graph["links"] if x["id"] == request.POST["link"]), None)
        else:
            item = graph_model.node(graph, request.POST.get("node"))
        if item is None:
            return JsonResponse({"error": "That item is not in the graph."}, status=400)
        is_node = not request.POST.get("link")
        choices = self.field_choices(rule_set, item, graph) if is_node else None
        changed, found = read_settings(item, values, choices)
        if found:
            return JsonResponse({"ok": False, "errors": found})
        if not is_node:
            return JsonResponse({"ok": True, "item": {**item, **changed}})
        before = copy.deepcopy(item)
        item.update(changed)
        if self.reads_score_ticks(rule_set) and graph_model.SHOW in values:
            if values[graph_model.SHOW] is True:
                item[graph_model.SHOW] = True
            else:
                item.pop(graph_model.SHOW, None)
        link_ids = [x["id"] for x in graph["links"]]
        notes = list(self.after_apply(rule_set, item, graph, before))
        gone = drop_vanished_links(graph, item["id"])
        if gone:
            notes.append(
                f"Removed {_wires(gone)} that no longer fit “{item.get('label') or item['type']}”."
            )
        kept = {x["id"] for x in graph["links"]}
        removed = [i for i in link_ids if i not in kept]
        return JsonResponse({"ok": True, "item": item, "notes": notes, "removed_links": removed})

    def do_connect(self, request, rule_set, graph):
        ends = [request.POST.get(k, "") for k in ("from_node", "from_port", "to_node", "to_port")]
        ok, reason = can_connect(graph, *ends)
        return JsonResponse({"ok": ok, "reason": reason})

    def do_save(self, request, rule_set, graph):
        posted = request.POST.get("base_hash", "")
        with transaction.atomic():
            # The library editor has no tournament lock: two Saves at the same moment must not both
            # pass the check against the row they read, so the row is locked and read again here.
            current = type(rule_set).objects.select_for_update().get(pk=rule_set.pk)
            stale = not token_matches(_edit_token(current.definition), posted)
            if not stale:
                graph_model.normalize_binds(graph)
                found = self.problems_of(current, graph)
                if not errors(found):
                    self.store(request, current, graph)
                    return redirect(request.get_full_path())
        if stale:
            return self.page(current, graph=graph, status=409, base_hash=posted)
        return self.page(current, graph=graph, status=400, found=found, base_hash=posted)

    def store(self, request, rule_set, graph) -> None:
        stored = self.stored_graph(rule_set)
        if stored is None or graph_model.canonical(stored) != graph_model.canonical(graph):
            rule_set.definition = graph
            rule_set.save(update_fields=["definition", "updated_at"])
            messages.success(request, self.saved_message())
        else:
            if stored != graph:  # only moved nodes or ticks: keep them, no new version
                rule_set.definition = graph
                # a tick alone leaves ``updated_at``: an open judge designer can still save
                ticks_only = stored is not None and _unticked(stored) == _unticked(graph)
                rule_set.save(update_fields=["definition", *([] if ticks_only else ["updated_at"])])
            if stored and graph_model.shown_nodes(stored) != graph_model.shown_nodes(graph):
                messages.success(request, "Saved. No score changes.")
            else:
                messages.info(request, "Nothing to save: there are no changes.")

    def do_try(self, request, rule_set, graph):
        graph_model.normalize_binds(graph)
        found = self.problems_of(rule_set, graph)
        opened_with = request.POST.get(
            "base_hash", ""
        )  # a later Save still sees another editor's save
        if errors(found):
            return self.page(
                rule_set,
                graph=graph,
                found=found,
                status=400,
                summary="These changes cannot be tried yet",
                base_hash=opened_with,
            )
        run = request.POST.get("try_run", "")
        run = run if run.isascii() and run.isdigit() else ""
        tried = self.try_it(rule_set, graph, run) if self.can_try else None
        return self.page(
            rule_set,
            graph=graph,
            found=found,
            tried=tried or {"error": "Nothing to try yet."},
            try_run=run,
            base_hash=opened_with,
        )
