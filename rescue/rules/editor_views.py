"""The rule graph editor's page and its actions.

``EditorMixin`` serves ``RuleSetEditView`` and ``LibraryEditView``. The browser keeps the draft
graph and posts it with every action; the server owns every rule (check, wiring, reading a
pop-up's values), and nothing reaches the stored rules until ``save``. Actions, decided by the
posted ``action``: ``check``, ``node_form``, ``link_form``, ``apply``, ``connect``, ``save``,
``try``. A garbled ``graph`` is a 400 with one sentence and stores nothing.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re

from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render

from core.web.nav import safe_next_url
from rescue.rules import editor_forms, library, preview
from rescue.rules.graph import changes as graph_changes
from rescue.rules.graph import dryrun
from rescue.rules.graph import model as graph_model
from rescue.rules.graph.catalogue import NODE_TYPES, can_connect, describe, new_node, ports_of
from rescue.rules.graph.check import Problem, check, errors
from rescue.rules.graph.fields import read_settings
from rescue.rules.graph.summary import summaries_json
from rescue.rules.models import RescueRuleSet

MAX_CHARS = 1_000_000
MAX_NODES = 400
MAX_LINKS = 1200
MAX_DEPTH = 16  # a graph is about eight levels deep; deeper is junk
SUMMARY_LINES = 25
CHANGE_LINES = 12
CARRIES = ("points", "count", "factor")
NEW_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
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


def _shape_problem(graph: dict) -> str:
    """A sentence when a node or link lacks what the editor itself always writes, else ""."""
    for number, n in enumerate(graph["nodes"], 1):
        settings = n.get("settings", {})
        if not isinstance(n.get("id"), str) or not n["id"]:
            return f"Node {number} has no id."
        if not isinstance(n.get("type"), str):
            return f"Node {number} has no type."
        if not isinstance(settings, dict) or settings.get("carries", "points") not in CARRIES:
            return f"Node {number} has settings this editor cannot read."
        if not all(isinstance(n.get(k, ""), str) for k in ("label", "binds")):
            return f"Node {number} has a name or link to the judge screen that is not text."
        if not isinstance(n.get("pos", {}), dict):
            return f"Node {number} has no valid position."
    for number, link in enumerate(graph["links"], 1):
        ends = (link.get("from"), link.get("to"))
        if not isinstance(link.get("id"), str) or not isinstance(link.get("type"), str):
            return f"Link {number} has no id or type."
        if not all(
            isinstance(e, dict)
            and isinstance(e.get("node"), str)
            and isinstance(e.get("port"), str)
            for e in ends
        ):
            return f"Link {number} does not say which ports it joins."
        if not isinstance(link.get("settings", {}), dict):
            return f"Link {number} has settings this editor cannot read."
    return ""


def read_posted(raw, rule_set: RescueRuleSet) -> dict:
    """The graph the browser posted, as a dict this editor can work on, or ``Garbled``."""
    if not isinstance(raw, str) or not raw.strip():
        raise Garbled("The graph was not sent. Reload the editor and try again.")
    if len(raw) > MAX_CHARS:
        raise Garbled("This rule graph is too large to save.")
    try:
        data = json.loads(raw)
    except ValueError, RecursionError:
        raise Garbled("The graph could not be read. Reload the editor and try again.") from None
    if _too_deep(data):
        raise Garbled("The graph is nested too deeply to be a rule graph.")
    try:
        graph = graph_model.read(data)
    except graph_model.GraphFormatError as error:
        raise Garbled(str(error)) from None
    if len(graph["nodes"]) > MAX_NODES or len(graph["links"]) > MAX_LINKS:
        raise Garbled(f"A rule graph can have at most {MAX_NODES} nodes and {MAX_LINKS} links.")
    if sentence := _shape_problem(graph):
        raise Garbled(sentence)
    graph["league"] = rule_set.league_type  # a draft cannot move a rule set to another league
    if not isinstance(graph.get("name"), str):
        graph["name"] = rule_set.name
    return graph


def graph_problems(graph: dict) -> list[Problem]:
    """The graph check, then the dry run when the check found no error."""
    found = check(graph)
    return found if errors(found) else [*found, *dryrun.problems(graph)]


def ports_json(graph: dict) -> dict:
    """``{node id: [port as dict]}`` for every node, so the browser can type a new link."""
    return {
        n["id"]: [dataclasses.asdict(p) for p in ports_of(n)]
        for n in graph["nodes"]
        if n["type"] in NODE_TYPES
    }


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

    template_name = "rescue/rule_set_editor.html"
    can_try = False

    def rule_set(self) -> RescueRuleSet:
        raise NotImplementedError

    def list_url(self) -> str:
        raise NotImplementedError

    def back_url(self) -> str:
        """Where Cancel goes: the page the editor was opened from (``?next=``), else the list."""
        return safe_next_url(self.request) or self.list_url()

    @staticmethod
    def stored_graph(rule_set: RescueRuleSet) -> dict | None:
        try:
            return graph_model.read(rule_set.definition)
        except graph_model.GraphFormatError:
            return None

    def get(self, request, *args, **kwargs):
        return self.page(self.rule_set())

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        if action not in ACTIONS:
            return HttpResponseBadRequest("Unknown action.")
        rule_set = self.rule_set()
        try:
            graph = read_posted(request.POST.get("graph"), rule_set)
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
    ):
        """The editor showing ``graph`` (default: the stored rules) with its problems."""
        stored = self.stored_graph(rule_set)
        graph = graph or stored or graph_model.empty_graph(rule_set.league_type, rule_set.name)
        baseline = stored or graph_model.empty_graph(rule_set.league_type, rule_set.name)
        found = graph_problems(graph) if found is None else found
        found = sorted(found, key=lambda p: p.level != "error")
        changes = graph_changes.sentences(baseline, graph)
        lines = [_problem_line(p) for p in found if p.level == "error"] if status == 400 else []
        ctx = self.get_context_data(
            rule_set=rule_set,
            old_format=stored is None,
            graph_text=json.dumps(graph, separators=(",", ":")),
            problems=[p.as_json() for p in found],
            rg_data={
                "palette": describe(),
                "problems": [p.as_json() for p in found],
                "ports": ports_json(graph),
                "summaries": summaries_json(graph),
                "counts": preview.map_counts(rule_set, stored) if stored else {},
                "league": rule_set.league_type,
            },
            changes=changes[:CHANGE_LINES],
            more_changes=max(0, len(changes) - CHANGE_LINES),
            summary_title=summary,
            summary_lines=lines[:SUMMARY_LINES],
            summary_more=max(0, len(lines) - SUMMARY_LINES),
            page_errors=list(page_errors),
            can_try=self.can_try,
            try_choices=preview.run_choices(rule_set) if self.can_try else [],
            try_run=try_run,
            tried=tried,
            back_url=self.back_url(),
            next_url=safe_next_url(self.request),
            used_by=library.used_by(rule_set),
            copies=rule_set.copies.count() if rule_set.is_library else 0,
        )
        return self.render_to_response(ctx, status=status)

    # ---- actions --------------------------------------------------------------------------

    def do_check(self, request, rule_set, graph):
        """Problems, ports and what saving would clear. Never stores."""
        stored = self.stored_graph(rule_set) or graph_model.empty_graph(
            rule_set.league_type, rule_set.name
        )
        return JsonResponse(
            {
                "problems": [p.as_json() for p in graph_problems(graph)],
                "ports": ports_json(graph),
                "summaries": summaries_json(graph),
                "cleared": graph_model.normalize_binds(copy.deepcopy(graph)),
                "changes": graph_changes.sentences(stored, graph),
            }
        )

    def do_node_form(self, request, rule_set, graph):
        new_type = request.POST.get("new_type")
        if new_type:
            if new_type not in NODE_TYPES:
                return JsonResponse({"error": "That node type does not exist."}, status=400)
            node = new_node(new_type, "new")
        else:
            node = graph_model.node(graph, request.POST.get("node"))
            if node is None:
                return JsonResponse({"error": "That node is not in the graph."}, status=400)
        popup = editor_forms.node_popup(node, graph, graph_problems(graph), is_new=bool(new_type))
        return render(request, "rescue/_graph_node_form.html", popup)

    def do_link_form(self, request, rule_set, graph):
        link = next((x for x in graph["links"] if x["id"] == request.POST.get("link")), None)
        if link is None:
            return JsonResponse({"error": "That link is not in the graph."}, status=400)
        return render(
            request,
            "rescue/_graph_link_form.html",
            editor_forms.link_popup(link, graph, graph_problems(graph)),
        )

    def do_apply(self, request, rule_set, graph):
        """Read a pop-up's typed ``values`` for a node, a new node (``new_type`` and ``id``) or a
        link. Answers ``{"ok": true, "item"}`` or ``{"ok": false, "errors": {field: sentence}}``."""
        try:
            values = json.loads(request.POST.get("values", ""))
        except ValueError, RecursionError:
            values = None
        if not isinstance(values, dict):
            return JsonResponse({"error": "The values could not be read."}, status=400)
        new_type, new_id = request.POST.get("new_type"), request.POST.get("id", "")
        if request.POST.get("link"):
            item = next((x for x in graph["links"] if x["id"] == request.POST["link"]), None)
        elif new_type:
            valid = new_type in NODE_TYPES and NEW_ID.fullmatch(new_id)
            item = (
                new_node(new_type, new_id)
                if valid and not graph_model.node(graph, new_id)
                else None
            )
        else:
            item = graph_model.node(graph, request.POST.get("node"))
        if item is None:
            return JsonResponse({"error": "That item is not in the graph."}, status=400)
        changed, found = read_settings(item, graph, values)
        if found:
            return JsonResponse({"ok": False, "errors": found})
        return JsonResponse({"ok": True, "item": {**item, **changed}})

    def do_connect(self, request, rule_set, graph):
        ends = [request.POST.get(k, "") for k in ("from_node", "from_port", "to_node", "to_port")]
        ok, reason = can_connect(graph, *ends, ignore_link=request.POST.get("ignore_link") or None)
        return JsonResponse({"ok": ok, "reason": reason})

    def do_save(self, request, rule_set, graph):
        graph_model.normalize_binds(graph)
        found = graph_problems(graph)
        if errors(found):
            return self.page(rule_set, graph=graph, found=found, status=400)
        stored = self.stored_graph(rule_set)
        if stored is None or graph_model.canonical(stored) != graph_model.canonical(graph):
            rule_set.definition = graph
            rule_set.save(update_fields=["definition", "updated_at"])
            messages.success(
                request, "Saved. Runs already scored keep the rules they were scored with."
            )
        else:
            if stored != graph:  # only moved nodes: keep the layout, no new version
                rule_set.definition = graph
                rule_set.save(update_fields=["definition", "updated_at"])
            messages.info(request, "Nothing to save: there are no changes.")
        return redirect(request.get_full_path())

    def do_try(self, request, rule_set, graph):
        graph_model.normalize_binds(graph)
        found = graph_problems(graph)
        if errors(found):
            return self.page(
                rule_set,
                graph=graph,
                found=found,
                status=400,
                summary="These changes cannot be tried yet",
            )
        run = request.POST.get("try_run", "")
        run = run if run.isascii() and run.isdigit() else ""
        tried = preview.try_it(rule_set, graph, run) if self.can_try else None
        return self.page(
            rule_set,
            graph=graph,
            found=found,
            tried=tried or {"error": "Nothing to try yet."},
            try_run=run,
        )
