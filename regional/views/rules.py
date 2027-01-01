"""The election rules of a region: the page that shows them as sentences, each rule's graph with
"Try it on a person", and the editor that changes a rule inside the draft of the bylaws.

Everybody who may read the bylaws may read the rules and open their graphs. A rule is only
ever changed in the region's draft (``regional.bylaws.drafts``); proposing the draft is the
motion on the bylaws.
"""

from dataclasses import dataclass

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.concurrency import token_matches
from core.rule_graph import model as graph_model
from core.rule_graph.check import Problem, errors
from core.rule_graph.editor_views import EditorMixin
from core.rule_graph.model import content_hash
from regional import access, board, leagues
from regional.bylaws import drafts, template
from regional.models import BylawsVersion, Election
from regional.rules import defaults, federation, in_force
from regional.rules.evaluation import ask
from regional.rules.facts import Book
from regional.rules.sentences import sentence
from regional.views.base import RegionMixin
from regional.views.bylaws import MayDraftMixin

SITE_FRAME = "documents/_site_frame.html"


def _may_draft(view) -> bool:
    return view.standing.insider and view.region.may_hold_elections


class RulesView(RegionMixin, TemplateView):
    """The rules in force as sentences. ``?change=1`` is the same page for somebody who wants
    to change a rule: the Federation's warning, and a way into the editor for each rule."""

    need = access.PUBLIC
    template_name = "regional/rules.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        region = self.region
        _settings, version = template.in_force(region)
        in_force_rules = in_force.rules_of(region)
        may_change = _may_draft(self)
        draft = drafts.draft_of(region) if may_change else None
        groups = []
        for heading, kind in defaults.GROUPS:
            rows = []
            for rule in defaults.RULES:
                if rule.kind != kind:
                    continue
                row = {
                    "rule": rule,
                    "sentence": sentence(rule.key, defaults.graph_of(in_force_rules, rule.key)),
                    "drafted": "",
                }
                if draft and not defaults.same(rule.key, in_force_rules, draft.rules):
                    row["drafted"] = sentence(rule.key, defaults.graph_of(draft.rules, rule.key))
                rows.append(row)
            groups.append((heading, rows))
        ctx.update(
            version=version,
            groups=groups,
            draft=draft,
            may_change=may_change,
            changing=may_change and "change" in self.request.GET,
            requirements=federation.REQUIRED,
        )
        return ctx


@dataclass
class RuleItem:
    """One rule as the editor's page takes the thing it shows."""

    rule: defaults.Rule
    definition: dict
    #: The graph that was stored could not be read, and ``definition`` is the default rule.
    unreadable: bool = False
    notes: str = ""
    is_library: bool = False
    #: The version of the bylaws the rule is shown from; None for the rules in force.
    version: BylawsVersion | None = None

    @property
    def name(self) -> str:
        return self.rule.title


def rule_item(rules, key: str) -> RuleItem:
    """The rule ``key`` of a version's ``rules`` for the editor's page. A stored graph that
    is no graph of this kind is not drawn: the page gets the default rule and says so."""
    rule = defaults.BY_KEY[key]
    graph = defaults.graph_of(rules, key)
    try:
        readable = graph_model.read(graph).get("league") == rule.scope
    except graph_model.GraphFormatError:
        readable = False
    if readable:
        return RuleItem(rule, graph)
    return RuleItem(rule, defaults.default_graph(key), unreadable=True)


class _RulePage(EditorMixin, TemplateView):
    """What the page that shows a rule's graph and the one that changes it share."""

    template_name = "regional/rule_graph.html"
    can_try = True
    read_only = False

    def rule(self) -> defaults.Rule:
        rule = defaults.BY_KEY.get(self.kwargs["rule"])
        if rule is None:
            raise Http404
        return rule

    def scope_of(self, item) -> str:
        return item.rule.scope

    def list_url(self) -> str:
        return reverse("regional:rules", kwargs={"slug": self.region.slug})

    def field_choices(self, item, node, graph):
        """The region's leagues, for the boxes that ask which league is meant."""
        return {"league": [(key, leagues.league_name(key)) for key in self.region.leagues]}

    def problems_of(self, item, graph) -> list[Problem]:
        """The engine's check, and the Federation's requirements the rule does not meet: those
        are shown in red and do not stop a Save."""
        found = super().problems_of(item, graph)
        if not errors(found):
            found += [
                Problem(
                    "error",
                    "federation",
                    f"The Federation requires that {requirement.stands_for} For that, this rule "
                    f"must {requirement.must} You can save it as it is: the draft and the "
                    "motion then carry a red warning.",
                    blocking=False,
                )
                for requirement in federation.failed_by(item.rule.key, graph)
            ]
        return found

    # ---- Try it on a person ---------------------------------------------------------------

    def may_try(self) -> bool:
        """The facts about a person are for the people of the region."""
        return self.standing.participant

    def elections(self, rule: defaults.Rule) -> list[tuple[str, str]]:
        """The votes a rule can be tried for: a branch for a chair, a league for a league's
        representative, and nothing to pick for a motion."""
        if rule.kind == defaults.CHAIR:
            return [
                (branch, f"Chair of the {leagues.BRANCH_NAMES[branch]} branch")
                for branch in board.branches(self.region)
            ]
        if rule.kind == defaults.LEAGUE_REP:
            return [
                (key, f"Representative of {leagues.league_name(key)}")
                for key in self.region.leagues
            ]
        return []

    def try_choices(self, item) -> list:
        if not self.may_try():
            return []
        return [(str(pk), member.name) for pk, member in self._members().items()]

    def _members(self) -> dict:
        rows = self.region.members.select_related("user__regional_profile")
        return {member.pk: member for member in rows}

    def try_it(self, item, graph, run: str) -> dict | None:
        if not self.may_try():
            return None
        member = self._members().get(int(run)) if run else None
        if member is None:
            return {"error": "Pick a person first."}
        rule = item.rule
        options = self.elections(rule)
        picked = self.request.POST.get("try_for", "")
        picked = picked if picked in dict(options) else (options[0][0] if options else "")
        asked = Election(
            region=self.region,
            kind=rule.kind,
            branch=picked if rule.kind == defaults.CHAIR else leagues.branch_of(picked),
            league=picked if rule.kind == defaults.LEAGUE_REP else "",
        )
        if rule.kind == defaults.MOTION:
            asked.branch = ""
        book = Book(self.region)
        answer = ask(rule.key, graph, member.user, asked, book)
        teams = 0
        if answer.yes and answer.votes == "team":
            teams = len(book.teams_of(member.user_id, {"league": "election"}, asked))
        return {
            "member": member,
            "answer": answer,
            "election": dict(options).get(picked, ""),
            "picked": picked,
            "teams": teams,
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(base_template=SITE_FRAME, **kwargs)
        item = kwargs.get("rule_set")
        if item is None:
            return ctx
        tried = kwargs.get("tried") or {}
        ctx.update(
            rule=item.rule,
            read_only=self.read_only,
            sentence=sentence(item.rule.key, item.definition),
            can_try=self.may_try(),
            try_elections=self.elections(item.rule),
            try_for=tried.get("picked", ""),
            failed=federation.failed_by(item.rule.key, item.definition),
        )
        return ctx


class RuleGraphView(RegionMixin, _RulePage):
    """A rule's graph, to read: the rule in force, or with ``?version=`` that of another
    version of the bylaws (the draft only for the people who may change it)."""

    need = access.PUBLIC
    read_only = True

    def version(self) -> BylawsVersion | None:
        """The version asked for; None for the rules in force."""
        number = self.request.GET.get("version", "")
        if not (number.isascii() and number.isdigit()):
            return None
        rows = self.region.bylaws.all()
        if not _may_draft(self):
            rows = rows.exclude(state=BylawsVersion.State.DRAFT)
        found = rows.filter(number=int(number)).first() if len(number) < 10 else None
        if found is None:
            raise Http404
        return found

    def rule_set(self):
        version = self.version()
        rules = version.rules if version else in_force.rules_of(self.region)
        item = rule_item(rules, self.rule().key)
        item.version = version
        return item

    def post(self, request, *args, **kwargs):
        """The one thing this page posts: "Try it on a person", on the rule as it is stored."""
        item = self.rule_set()
        if request.POST.get("action") != "try" or not self.may_try():
            return HttpResponseBadRequest("This page shows the rule. It cannot be changed here.")
        run = request.POST.get("try_run", "")
        run = run if run.isascii() and run.isdigit() and len(run) < 10 else ""
        return self.page(item, tried=self.try_it(item, item.definition, run), try_run=run)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        item = kwargs.get("rule_set")
        if item is not None:
            ctx["shown_version"] = item.version
            ctx["may_change"] = _may_draft(self)
        return ctx


class RuleEditView(MayDraftMixin, _RulePage):
    """The editor on a rule of the region's draft; saving writes the draft, and starts one
    from the bylaws in force when the region has none."""

    def _draft(self, lock: bool = False) -> BylawsVersion:
        found = drafts.draft_of(self.region, lock=lock)
        return found or drafts.new_draft(self.region, self.request.user)

    def rule_set(self):
        return rule_item(self._draft().rules, self.rule().key)

    def list_url(self) -> str:
        return reverse("regional:bylaws_propose", kwargs={"slug": self.region.slug})

    def do_save(self, request, item, graph):
        posted = request.POST.get("base_hash", "")
        found = []
        with transaction.atomic():
            draft = self._draft(lock=True)
            current = rule_item(draft.rules, item.rule.key)
            stale = not token_matches(content_hash(current.definition), posted)
            if not stale:
                found = self.problems_of(current, graph)
                if not errors(found):
                    try:
                        with transaction.atomic():
                            self._store(request, draft, current, graph)
                    except IntegrityError:  # somebody else started the region's draft just now
                        stale = True
                    else:
                        return redirect(self.back_url())
        if stale:
            return self.page(current, graph=graph, status=409, base_hash=posted)
        return self.page(current, graph=graph, status=400, found=found, base_hash=posted)

    def _store(self, request, draft: BylawsVersion, current: RuleItem, graph: dict) -> None:
        key = current.rule.key
        same = graph_model.canonical(current.definition) == graph_model.canonical(graph)
        if same and not current.unreadable:
            messages.info(request, "Nothing to save: there are no changes.")
            return
        rules = dict(draft.rules) if isinstance(draft.rules, dict) else {}
        if defaults.is_default(key, graph):
            rules.pop(key, None)
        else:
            rules[key] = graph
        draft.rules = rules
        draft.changed_clauses = template.against_requirements(self.region, draft)
        draft.text = template.render(self.region, draft.settings, items=draft.items)
        draft.save()
        messages.success(
            request,
            f"Saved in the draft of version {draft.number}: {current.rule.title.lower()}. "
            "It is not in force.",
        )
