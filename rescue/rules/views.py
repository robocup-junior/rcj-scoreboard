"""Pages of the rule sets: the tournament's Rule sets tab, the site library, the editor, and a
stage's rules (choose another rule set, re-score).

Library and copies share one list template and one editor, as in the other template libraries
(docs/DESIGN.md, "Template library tab")."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.models import League
from core.roles import Cap, Sport
from core.shorturl import SiteAdminRequiredMixin
from core.web.nav import append_next, safe_next_url
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    multi_cleaner,
    resolve_filters,
)
from core.web.ui import tab_list
from rescue.league_provisioning import SUBLEAGUE_STAGE_TYPES
from rescue.models import RescueLeagueConfig
from rescue.rules import editor, library, preview, rescore
from rescue.rules.library import library_rows
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.schema import empty_definition
from rescue.rules.service import NoRuleSet, rule_set_for
from rescue.views.guards import _require_rescue_stage, _require_run_stage

RULE_SETS_LIST = "rescue_rule_sets"
SITE_RULE_SETS_LIST = "rescue_rule_sets_site"
LEAGUE_TYPES = [(value, label) for value, label in RescueRuleSet.League.choices]


def _used_by(rows):
    """``{rule set pk: [stage names]}`` of the stages that score with each of ``rows``."""
    links = RescueStageRules.objects.filter(rule_set__in=rows).select_related("stage__league")
    used: dict[int, list[str]] = {}
    for link in links:
        used.setdefault(link.rule_set_id, []).append(link.stage.league.abbrev)
    return used


def _league_types(leagues) -> set[str]:
    """The rule set league types the Rescue ``leagues`` score with (Line Entry: line, ...)."""
    configs = RescueLeagueConfig.objects.filter(league__in=leagues)
    return {SUBLEAGUE_STAGE_TYPES[c.subleague] for c in configs}


class RuleSetListMixin:
    """The list of the Rule sets tab (this tournament's copies and the library, shaped like the
    Checklists tab) and of the site library page (``tournament_scope`` None)."""

    template_name = "rescue/rule_sets.html"
    tournament_scope = None
    carry = ()

    def library_edit_url(self, row):
        return reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})

    def tournament_context(self):
        tournament = self.tournament_scope
        leagues = list(
            League.objects.filter(tournament=tournament, league_type=League.Type.RESCUE).order_by(
                "order", "abbrev"
            )
        )
        spec = FilterSpec(
            key=RULE_SETS_LIST,
            fields={
                "q": clean_text,
                "league": leagues_cleaner(tournament, within={lg.pk for lg in leagues}),
            },
            multi=frozenset({"league"}),
            carry=self.carry,
        )
        state = resolve_filters(self.request, tournament, spec)
        everything = RescueRuleSet.objects.filter(tournament=tournament, archived=False)
        shown, library = everything, library_rows()
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
            library = library.filter(name__icontains=state.values["q"])
        if "league" in state.values:
            types = _league_types(state.values["league"])
            shown, library = (
                shown.filter(league_type__in=types),
                library.filter(league_type__in=types),
            )
        copies = {r.source_id: r for r in everything if r.source_id}
        rows = list(shown.select_related("source"))
        used = _used_by(rows)
        here = self.request.get_full_path()
        return {
            "rows": [
                {
                    "rule_set": r,
                    "url": append_next(self.edit_url(r), here),
                    "users": used.get(r.pk, []),
                }
                for r in rows
            ],
            "library": [
                {
                    "rule_set": r,
                    "copy": copies.get(r.pk),
                    "copy_url": self.edit_url(copies[r.pk]) if r.pk in copies else "",
                    "original_url": self.library_edit_url(r),
                }
                for r in library
            ],
            "league_groups": league_filter_groups(leagues),
            "selected_leagues": sorted(lg.pk for lg in state.values.get("league", [])),
            **filter_bar_context(
                spec, state, shown=len(rows), total=everything.count(), noun="rule set"
            ),
        }

    def site_context(self):
        types = dict(LEAGUE_TYPES)
        spec = FilterSpec(
            key=SITE_RULE_SETS_LIST,
            fields={"q": clean_text, "type": multi_cleaner(set(types))},
            multi=frozenset({"type"}),
        )
        state = resolve_filters(self.request, None, spec)
        everything = library_rows()
        shown = everything
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
        if "type" in state.values:
            shown = shown.filter(league_type__in=state.values["type"])
        rows = list(shown.annotate(copy_count=Count("copies", distinct=True)))
        return {
            "site_rows": [{"rule_set": r, "url": self.library_edit_url(r)} for r in rows],
            "type_choices": LEAGUE_TYPES,
            "selected_types": state.values.get("type", []),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="rule set",
                choices=(("type", "League", types),),
            ),
        }

    def list_context(self):
        base = {"scope": self.tournament_scope, "new_for_choices": LEAGUE_TYPES, "new_for": "line"}
        if self.tournament_scope is None:
            return {**base, **self.site_context()}
        return {**base, **self.tournament_context(), "archived": self.tournament_scope.is_archived}

    def apply_action(self, request, back):
        """A posted action of the tournament's rule set list (create, copy_library, copy, update,
        delete); ``back`` is the response that shows the list again."""
        action = request.POST.get("action", "create")
        pk = request.POST.get("rule_set")
        if action == "create":
            row = self.create_rule_set(request, self.tournament)
            if row is None:
                return back
            return redirect("rescue:rule_set_edit", slug=self.tournament.slug, pk=row.pk)
        if action == "copy_library":
            site = get_object_or_404(library_rows(), pk=pk)
            copy = library.copy_to_tournament([site], self.tournament)[0]
            messages.success(request, f"Copied {site.name} as {copy.name}.")
            return redirect("rescue:rule_set_edit", slug=self.tournament.slug, pk=copy.pk)
        row = get_object_or_404(RescueRuleSet, pk=pk, tournament=self.tournament, archived=False)
        if action == "copy":
            copy = library.copy_one(row, self.tournament, link=False)
            copy.source = row.source
            copy.save(update_fields=["source"])
            messages.success(request, f"Copied as {copy.name}.")
        elif action == "update":
            if row.source is None:
                raise Http404
            library.update_from_library(row)
            messages.success(
                request, f"{row.name} now has the library's rules. Nothing was re-scored."
            )
        elif action == "delete":
            if library.used_by(row):
                messages.error(request, f"{row.name} is used by a stage and cannot be deleted.")
            else:
                row.delete()
                messages.success(request, "Rule set deleted.")
        else:
            raise Http404
        return back

    def create_rule_set(self, request, tournament):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        league_type = request.POST.get("league_type")
        if not name or league_type not in dict(LEAGUE_TYPES):
            messages.error(request, "Give the new rule set a name and a league.")
            return None
        taken = RescueRuleSet.objects.filter(tournament=tournament, name=name, archived=False)
        if taken.exists():
            messages.error(request, f"There is already a rule set called {name}.")
            return None
        row = RescueRuleSet.objects.create(
            tournament=tournament,
            name=name,
            league_type=league_type,
            year=datetime.date.today().year,
            definition=empty_definition(),
        )
        messages.success(request, f"Created the rule set {row.name}.")
        return row


class RuleSetsView(
    TournamentLockedPostMixin, RuleSetListMixin, CapabilityRequiredMixin, TemplateView
):
    """The Rule sets tab: this tournament's rule sets and the site library to copy from."""

    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE

    @property
    def tournament_scope(self):
        return self.tournament

    def edit_url(self, row):
        return reverse("rescue:rule_set_edit", kwargs={"slug": self.tournament.slug, "pk": row.pk})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            self.list_context(),
            tournament=self.tournament,
            base_template="tournament/_base_tournament.html",
            is_site_admin=self.request.user.is_superuser,
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        return self.apply_action(request, redirect("rescue:rule_sets", slug=self.tournament.slug))


class LibraryView(SiteAdminRequiredMixin, RuleSetListMixin, TemplateView):
    """The site library: new rule set, load the bundled ones, open one to edit."""

    def edit_url(self, row):
        return self.library_edit_url(row)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            self.list_context(), is_site_admin=True, base_template="documents/_site_frame.html"
        )
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "create":
            row = self.create_rule_set(request, None)
            if row is not None:
                return redirect("rescue_rules:library_edit", pk=row.pk)
        elif action == "load":
            written = library.load_bundled()
            messages.success(request, f"Loaded the bundled rule sets ({written} added or updated).")
        else:
            raise Http404
        return redirect("rescue_rules:library")


class EditorMixin:
    """One rule set in one page: a card per item, saved one card at a time."""

    template_name = "rescue/rule_set_editor.html"

    def rule_set(self) -> RescueRuleSet:
        raise NotImplementedError

    def list_url(self) -> str:
        raise NotImplementedError

    def back_url(self) -> str:
        """Where Back goes: the page the editor was opened from (``?next=``), else the list."""
        return safe_next_url(self.request) or self.list_url()

    def page(self, rule_set, *, error="", posted=None, posted_at=None, status=200, definition=None):
        """The editor. ``definition`` (default: the saved rules) is what Try it scores with."""
        definition = definition or rule_set.definition
        run_pk = (posted or {}).get("try_run") or self.request.GET.get("try_run") or ""
        tried = (
            preview.try_it(rule_set, definition, run_pk)
            if self.request.GET.get("try_run") is not None or posted
            else None
        )
        ctx = self.get_context_data(
            rule_set=rule_set,
            tried=tried,
            try_run=run_pk,
            try_choices=preview.run_choices(rule_set),
            sections=editor.sections(
                rule_set.definition,
                rule_set.league_type,
                posted,
                posted_at,
                {"counts": preview.map_counts(rule_set, rule_set.definition)},
            ),
            assembly=editor.ASSEMBLY,
            error=error,
            list_url=self.back_url(),
            next_url=safe_next_url(self.request),
            used_by=library.used_by(rule_set),
            copies=rule_set.copies.count() if rule_set.is_library else 0,
        )
        return self.render_to_response(ctx, status=status)

    def get(self, request, *args, **kwargs):
        return self.page(self.rule_set())

    def save_card(self, request):
        rule_set = self.rule_set()
        data = editor.flat(request.POST)
        at = None
        if data.get("action") != "add" and data.get("section") in editor.SECTIONS:
            at = (data["section"], int(data.get("index") or 0))
        try:
            new = editor.apply(rule_set.definition, data, rule_set.league_type)
        except editor.CardError as exc:
            return self.page(rule_set, error=str(exc), posted=data, posted_at=at, status=400)
        if data.get("action") == "try":
            return self.page(rule_set, posted=data, posted_at=at, definition=new)
        if new != rule_set.definition:
            rule_set.definition = new
            rule_set.save(update_fields=["definition", "updated_at"])
            messages.success(
                request, "Saved. Runs already scored keep the rules they were scored with."
            )
        return redirect(request.get_full_path() + f"#{data.get('section', '')}")


class RuleSetEditView(
    TournamentLockedPostMixin, EditorMixin, CapabilityRequiredMixin, TemplateView
):
    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet, pk=self.kwargs["pk"], tournament=self.tournament, archived=False
        )

    def list_url(self):
        return reverse("rescue:rule_sets", kwargs={"slug": self.tournament.slug})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(tournament=self.tournament, base_template="tournament/_base_tournament.html")
        return ctx

    def locked_post(self, request, *args, **kwargs):
        return self.save_card(request)


class LibraryEditView(SiteAdminRequiredMixin, EditorMixin, TemplateView):
    def get_context_data(self, **kwargs):
        return super().get_context_data(base_template="documents/_site_frame.html", **kwargs)

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet, pk=self.kwargs["pk"], tournament__isnull=True, archived=False
        )

    def list_url(self):
        return reverse("rescue_rules:library")

    def post(self, request, *args, **kwargs):
        return self.save_card(request)


class StageRulesView(
    TournamentLockedPostMixin,
    RuleSetListMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A run stage's rules, in two tabs: the active rule set (its elements, version status, Edit,
    Re-score) and the templates (this tournament's rule sets and the library, with "Use for this
    stage")."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/stage_rules.html"
    carry = ("tab",)

    @property
    def tournament_scope(self):
        return self.tournament

    def _stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

    @property
    def tab(self):
        return "templates" if self.request.GET.get("tab") == "templates" else "active"

    def page_url(self, tab="active"):
        stage = self._stage()
        url = reverse(
            "rescue:stage_rules",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )
        return url if tab == "active" else f"{url}?tab={tab}"

    def edit_url(self, row):
        return reverse("rescue:rule_set_edit", kwargs={"slug": self.tournament.slug, "pk": row.pk})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self._stage()
        try:
            current = rule_set_for(stage)
        except NoRuleSet:
            current = None
        ctx.update(
            tournament=self.tournament,
            league=stage.league,
            stage=stage,
            current=current,
            tab=self.tab,
            tabs=tab_list(
                self.tab,
                [
                    ("active", "Active rule set", self.page_url()),
                    ("templates", "Templates", self.page_url("templates")),
                ],
            ),
            stage_url=reverse(
                "rescue:stage",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            ),
            is_site_admin=self.request.user.is_superuser,
        )
        if self.tab == "templates":
            ctx.update(self.list_context(), usable_type=stage.stage_type)
        elif current:
            ctx.update(
                stale=sorted(rescore.stale_counts(stage).items()),
                elements=current.definition["elements"],
                edit_url=append_next(self.edit_url(current), self.request.get_full_path()),
            )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        if request.POST.get("action") != "use":
            return self.apply_action(request, redirect(self.page_url("templates")))
        row = get_object_or_404(
            RescueRuleSet,
            pk=request.POST.get("rule_set") or 0,
            tournament=self.tournament,
            league_type=stage.stage_type,
            kind=RescueRuleSet.Kind.STANDARD,
            archived=False,
        )
        RescueStageRules.objects.update_or_create(stage=stage, defaults={"rule_set": row})
        messages.success(
            request, f"{stage.name} now scores with {row.name}. Nothing was re-scored."
        )
        return redirect(self.page_url())


class StageRescoreView(StageRulesView):
    """Confirm page of "Re-score with the current rules": old and new score per run."""

    template_name = "rescue/stage_rescore.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = rescore.plan(self._stage())
        ctx["writable"] = sum(1 for r in ctx["rows"] if r.new is not None)
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        count = rescore.apply(stage)
        messages.success(request, f"Re-scored {count} run{'s' if count != 1 else ''}.")
        return redirect(
            "rescue:stage", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


def rules_card(stage, caps) -> dict | None:
    """The Rules card of a run stage's page, or None for a stage without rules."""
    try:
        rule_set = rule_set_for(stage)
    except NoRuleSet:
        return None
    stale = rescore.stale_counts(stage)
    return {
        "rule_set": rule_set,
        "elements": len(rule_set.definition["elements"]),
        "stale_runs": sum(stale.values()),
        "can_configure": "league.configure" in caps,
    }
