"""Pages of the rule sets: the site library, the editor, and a stage's rules (the editor of the
rule set it uses, with the dialog to choose another one, and re-scoring).

Library and copies share one list template and one editor, as in the other template libraries
(docs/DESIGN.md, "Template library tab")."""

from __future__ import annotations

import datetime
from functools import cached_property

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import Stale, token_matches
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from core.rule_graph import model as graph_model
from core.rule_graph.editor_views import EditorMixin
from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView
from core.web.nav import safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from rescue.elements import embed
from rescue.judge import screen as judge_screen
from rescue.models import RescueRun
from rescue.rules import library, preview, rescore
from rescue.rules.library import library_rows
from rescue.rules.models import RescueRuleSet, RescueStageRules, version_hash
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant
from rescue.views.guards import _is_map_stage, _require_rescue_stage, _require_run_stage

RULE_SETS_LIST = "rescue_rule_sets"
SITE_RULE_SETS_LIST = "rescue_rule_sets_site"
LEAGUE_TYPES = [(value, label) for value, label in RescueRuleSet.League.choices]
#: Why a rule set that scored runs stays (the Delete refusal and the list's disabled Delete).
SCORED_RUNS_REASON = (
    "scored runs, so it cannot be deleted. Those runs keep the rules they were scored with."
)


YEAR_ERROR = "Enter a year from 2000 to 2100."
#: A library rule set's posted year.
YEAR_FIELD = forms.IntegerField(
    min_value=2000,
    max_value=2100,
    error_messages=dict.fromkeys(("required", "invalid", "min_value", "max_value"), YEAR_ERROR),
)


def posted_pk(request) -> int:
    """The posted ``rule_set`` id; 0 (no such row, so a 404) for anything that is not a number."""
    value = request.POST.get("rule_set", "")
    return int(value) if value.isascii() and value.isdigit() else 0


class RuleSetListMixin:
    """The rule set lists: of a stage's "Change rule set" dialog (this tournament's copies and the
    library) and of the site library page (``tournament_scope`` None)."""

    template_name = "rescue/rule_sets.html"
    tournament_scope = None
    carry = ()
    fixed: dict = {}  # tournament lists only: league_type, variant and kind the page is for

    def used_by(self, rows):
        """``{rule set pk: [{"name", "url", "here"}]}``: the stages that score with each of
        ``rows``, each linked to its rules (``here``: the page's own stage)."""
        links = RescueStageRules.objects.filter(rule_set__in=rows).select_related("stage__league")
        used: dict[int, list[dict]] = {}
        for link in links:
            stage = link.stage
            url = reverse(
                "rescue:stage_rules",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            )
            here = getattr(self, "stage", None)
            used.setdefault(link.rule_set_id, []).append(
                {
                    "name": f"{stage.league.abbrev} · {stage.name}",
                    "url": url,
                    "here": here is not None and here.pk == stage.pk,
                }
            )
        return used

    def library_edit_url(self, row):
        return reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})

    def tournament_context(self):
        """This tournament's rule sets and the library, narrowed to ``self.fixed``: the league
        type, variant and kind of the stage the page is for."""
        tournament = self.tournament_scope
        everything = RescueRuleSet.objects.filter(
            tournament=tournament, archived=False, **self.fixed
        )
        shown, library = everything, library_rows().filter(**self.fixed)
        copies = {r.source_id: r for r in everything if r.source_id}
        rows = list(shown.select_related("source"))
        used = self.used_by(rows)
        scored = set(
            RescueRun.objects.filter(rule_version__rule_set__in=rows)
            .values_list("rule_version__rule_set_id", flat=True)
            .distinct()
        )
        return {
            "scored_reason": SCORED_RUNS_REASON,
            "rows": [
                {
                    "rule_set": r,
                    "url": self.edit_url(r),
                    "users": used.get(r.pk, []),
                    "scored_runs": r.pk in scored,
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
        if self.fixed:
            base["fixed_label"] = RescueRuleSet.League(self.fixed["league_type"]).label
        if self.tournament_scope is None:
            return {**base, **self.site_context()}
        return {**base, **self.tournament_context(), "archived": self.tournament_scope.is_archived}

    def apply_action(self, request):
        """A posted action of the tournament's rule set list (create, copy_library, copy, update,
        delete)."""
        action = request.POST.get("action", "create")
        pk = posted_pk(request)
        if action == "create":
            self.create_rule_set(request, self.tournament)
            return
        if action == "copy_library":
            site = get_object_or_404(library_rows().filter(**self.fixed), pk=pk)
            copy = library.copy_to_tournament([site], self.tournament)[0]
            messages.success(request, f"Copied {site.name} as {copy.name}.")
            return
        # Only a rule set this page lists: the stage's league type, variant and kind.
        row = get_object_or_404(
            RescueRuleSet, pk=pk, tournament=self.tournament, archived=False, **self.fixed
        )
        if action == "copy":
            copy = library.copy_one(row, self.tournament, link=False)
            copy.source = row.source
            copy.save(update_fields=["source"])
            messages.success(request, f"Copied as {copy.name}.")
        elif action == "update":
            if row.source is None:
                raise Http404
            reason = unusable_reason(row.source.definition) if library.used_by(row) else None
            if reason:  # a stage scores with this rule set: never swap in rules that cannot score
                messages.error(
                    request,
                    f"{row.name} is used by a stage and the library's rules cannot score runs "
                    f"yet: {reason}. It was left as it is.",
                )
            else:
                library.update_from_library(row)
                messages.success(
                    request, f"{row.name} now has the library's rules. Nothing was re-scored."
                )
        elif action == "delete":
            if library.used_by(row):
                messages.error(request, f"{row.name} is used by a stage and cannot be deleted.")
            elif RescueRun.objects.filter(rule_version__rule_set=row).exists():
                messages.error(request, f"{row.name} {SCORED_RUNS_REASON}")
            else:
                row.delete()
                messages.success(request, "Rule set deleted.")
        else:
            raise Http404

    def create_rule_set(self, request, tournament):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        league_type = self.fixed.get("league_type") or request.POST.get("league_type")
        if not name or league_type not in dict(LEAGUE_TYPES):
            messages.error(request, "Give the new rule set a name and a league.")
            return None
        taken = RescueRuleSet.objects.filter(tournament=tournament, name=name, archived=False)
        if tournament is None and name in library.bundled_names():
            messages.error(request, f"{name} is a bundled rule set's name. Choose another name.")
            return None
        if taken.exists():
            messages.error(request, f"There is already a rule set called {name}.")
            return None
        year = datetime.date.today().year
        if tournament is None:  # only the site library's form asks for a year
            try:
                year = YEAR_FIELD.clean(request.POST.get("year", year))
            except ValidationError as error:
                messages.error(request, error.messages[0])
                return None
        row = RescueRuleSet.objects.create(
            tournament=tournament,
            name=name,
            league_type=league_type,
            variant=self.fixed.get("variant", ""),
            kind=self.fixed.get("kind", RescueRuleSet.Kind.STANDARD),
            year=year,
            definition=graph_model.empty_graph(league_type, name),
        )
        messages.success(request, f"Created the rule set {row.name}.")
        return row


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
        elif action == "delete":
            row = get_object_or_404(library_rows(), pk=posted_pk(request))
            copies = library.delete_row(row)
            messages.success(
                request,
                f"Deleted {row.name}."
                + (
                    f" {copies} tournament cop{'y keeps its' if copies == 1 else 'ies keep their'} rules."
                    if copies
                    else ""
                ),
            )
        else:
            return HttpResponseBadRequest("Unknown action.")
        return redirect("rescue_rules:library")


class RescueEditorMixin(EditorMixin):
    """The rule graph editor for Rescue rule sets: the stages that use it, and "Try these changes"."""

    template_name = "rescue/rule_set_editor.html"

    def used_by_names(self, item):
        return library.used_by(item)

    def try_choices(self, item):
        return preview.run_choices(item)

    def try_it(self, item, graph, run):
        return preview.try_it(item, graph, run)

    def saved_message(self):
        return "Saved. Runs already scored keep the rules they were scored with."


class StageRulesMixin(RuleSetListMixin):
    """A run stage's rules: the rule sets that fit it, listed in the "Change rule set" dialog."""

    @property
    def tournament_scope(self):
        return self.tournament

    @property
    def fixed(self):
        """The rule sets that fit this stage: its league type and variant, main competition."""
        stage = self._stage()
        return {
            "league_type": stage.stage_type,
            "variant": wanted_variant(stage),
            "kind": RescueRuleSet.Kind.STANDARD,
        }

    def _stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

    def stage_url(self, name, **kwargs):
        stage = self._stage()
        kwargs.update(slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk)
        return reverse(name, kwargs=kwargs)

    def page_url(self):
        return self.stage_url("rescue:stage_rules")

    def edit_url(self, row):
        return self.stage_url("rescue:rule_set_edit", rule_set=row.pk)

    def dialog_context(self):
        try:
            current = rule_set_for(self._stage())
        except NoRuleSet:
            current = None
        return {
            **self.list_context(),
            "active_rule_set": current,
            "rules_url": self.page_url(),
            "change_open": "change" in self.request.GET,
            "is_site_admin": self.request.user.is_superuser,
        }


class RuleSetEditView(
    TournamentLockedPostMixin,
    RescueEditorMixin,
    StageRulesMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A tournament's rule set as a graph, on a stage: the page its Rules tile opens."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def post(self, request, *args, **kwargs):
        """Only save and try take the tournament lock; the pop-ups and the check read only."""
        if request.POST.get("action") in ("save", "try"):
            return super().post(request, *args, **kwargs)
        return RescueEditorMixin.post(self, request, *args, **kwargs)

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet,
            pk=self.kwargs["rule_set"],
            tournament=self.tournament,
            league_type=self._stage().stage_type,
            archived=False,
        )

    @property
    def can_try(self):
        return bool(preview.stages_of(self.rule_set()))

    def list_url(self):
        return self.stage_url("rescue:stage")

    def strip_context(self, rule_set, current):
        """What the strip above the graph and its warnings say about ``rule_set`` on this stage
        (``current``: the rules the stage scores with, None when it has none it can read)."""
        stage = self._stage()
        ctx = {
            "mine": RescueStageRules.objects.filter(stage=stage, rule_set=rule_set).exists(),
            "fits": all(getattr(rule_set, name) == value for name, value in self.fixed.items()),
        }
        if self.stored_graph(rule_set) is not None:
            ctx["version"] = rule_set.versions.filter(
                content_hash=version_hash(rule_set.definition, rule_set.layout)
            ).first()
        if current and ctx["mine"]:
            stale = rescore.stale_count(stage)
            ctx["stale_runs"] = stale
            ctx["kept_runs"] = rescore.older_counts(stage) - stale
            if _is_map_stage(stage):
                ctx["judge_todos"] = judge_screen.todos_for(stage)
        return ctx

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            self.dialog_context(),
            tournament=self.tournament,
            stage=self._stage(),
            base_template="tournament/_base_tournament.html",
        )
        ctx.update(self.strip_context(ctx["rule_set"], ctx["active_rule_set"]))
        return ctx


class LibraryCopyRuleSetView(LibraryCopyView):
    edit_route = "rescue_rules:library_edit"

    def rows(self):
        return library_rows()

    def copy(self, row):
        return library.copy_in_library(row)


class LibraryEditView(SiteAdminRequiredMixin, RescueEditorMixin, TemplateView):
    problem_card = False
    #: What a refused "Save year" shows instead of the stored year.
    refused_year: dict = {}

    def get_context_data(self, **kwargs):
        item = kwargs["rule_set"]
        # A bundled rule set keeps the year it ships with: loading would write it back.
        if item.name not in library.bundled_names():
            kwargs["year_form"] = {"value": item.year, "base": item.year, **self.refused_year}
        return super().get_context_data(base_template="documents/_site_frame.html", **kwargs)

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "year":
            return self.save_year(request, self.rule_set())
        return super().post(request, *args, **kwargs)

    def save_year(self, request, rule_set):
        """Store the posted year and nothing else."""
        if rule_set.name in library.bundled_names():
            raise PermissionDenied
        typed, seen = request.POST.get("year", ""), request.POST.get("base_year")
        try:
            year = YEAR_FIELD.clean(typed)
            with transaction.atomic():
                current = RescueRuleSet.objects.select_for_update().get(pk=rule_set.pk)
                if not token_matches(current.year, seen):
                    raise Stale(current)
                if year != current.year:
                    current.year = year
                    current.save(update_fields=["year", "updated_at"])
                    messages.success(request, "Year saved.")
        except ValidationError as error:
            status, message = 400, error.messages[0]
        except Stale as error:
            status, message = 409, str(error)
        else:
            return redirect(request.get_full_path())
        self.refused_year = {"value": typed, "base": seen, "error": message, "status": status}
        response = self.page(self.rule_set())
        response.status_code = status
        return response

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet, pk=self.kwargs["pk"], tournament__isnull=True, archived=False
        )

    def list_url(self):
        return reverse("rescue_rules:library")


class StageRulesView(
    TournamentLockedPostMixin,
    StageRulesMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A stage's rules address. With a rule set it leads to its editor; without one it shows the
    page's frame with the "Change rule set" dialog open. Posts are the dialog's and the strip's
    actions."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/stage_rules.html"
    with_lists = True  # the re-score page needs no rule set lists

    def get(self, request, *args, **kwargs):
        stage = self._stage()
        link = (
            RescueStageRules.objects.select_related("rule_set")
            .filter(
                stage=stage,
                rule_set__tournament=self.tournament,
                rule_set__league_type=stage.stage_type,
                rule_set__archived=False,
            )
            .first()
        )
        if link is None:
            return super().get(request, *args, **kwargs)
        url = self.edit_url(link.rule_set)
        # an old-format rule set cannot score: the dialog opens with it
        if "change" in request.GET or EditorMixin.stored_graph(link.rule_set) is None:
            url += "?change=1"
        return redirect(url)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self._stage()
        ctx.update(tournament=self.tournament, league=stage.league, stage=stage)
        if self.with_lists:
            ctx.update(self.dialog_context(), change_open=True)
        else:
            try:
                ctx["active_rule_set"] = rule_set_for(stage)
            except NoRuleSet:
                ctx["active_rule_set"] = None
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        action = request.POST.get("action")
        back = safe_next_url(request) or self.page_url()
        if action != "use":
            self.apply_action(request)
            pk = posted_pk(request)
            if (
                action == "delete"
                and back == self.stage_url("rescue:rule_set_edit", rule_set=pk)
                and not RescueRuleSet.objects.filter(pk=pk).exists()
            ):
                back = self.page_url()
            return redirect(f"{back}?change=1" if "change" in request.POST else back)
        row = get_object_or_404(
            RescueRuleSet,
            pk=posted_pk(request),
            tournament=self.tournament,
            archived=False,
            **self.fixed,
        )
        if reason := unusable_reason(row.definition):
            messages.error(
                request,
                f"{row.name} cannot score runs yet: {reason}. Open it in the editor and fix it first.",
            )
            return redirect(back)
        RescueStageRules.objects.update_or_create(stage=stage, defaults={"rule_set": row})
        messages.success(
            request, f"{stage.name} now scores with {row.name}. Nothing was re-scored."
        )
        return redirect(self.page_url())


class StageRescoreView(StageRulesView):
    """Confirm page of re-scoring: old and new score per run, a required reason, and the choice to
    include signed runs. ``?judged=1`` lists every judged run of the stage, ``?runs=<id>`` (the
    runs ticked on the Runs page) only those; neither: the runs scored with other rules."""

    template_name = "rescue/stage_rescore.html"
    with_lists = False
    get = TemplateView.get

    def _data(self):
        return self.request.POST if self.request.method == "POST" else self.request.GET

    @cached_property
    def map_updates(self) -> list[dict]:
        """The stage's locked maps whose embedded types changed at their source: ``{"map", "changes",
        "chosen"}``; ``chosen`` is the host's "Update this map's types too, for re-scoring" tick."""
        ticked = {int(i) for i in self._data().getlist("update_maps") if i.isdigit()}
        return [
            {**c, "chosen": c["map"].pk in ticked} for c in embed.rescore_candidates(self._stage())
        ]

    def _options(self) -> dict:
        data = self._data()
        ids = data.getlist("runs")
        return {
            "run_ids": [int(i) for i in ids if i.isdigit()] if ids else None,
            "judged": data.get("judged") == "1",
            "include_signed": data.get("include_signed") == "1",
            # the ticked maps, scored with their types brought up to date (in memory; saved on apply)
            "maps": {
                u["map"].pk: embed.updated_map_for_rescoring(u["map"])
                for u in self.map_updates
                if u["chosen"]
            },
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        options = self._options()
        ctx["rows"] = rescore.plan(self._stage(), **options) if ctx["active_rule_set"] else []
        writable = [r for r in ctx["rows"] if r.writable]
        ctx["writable"] = len(writable)
        ctx["changing"] = sum(1 for r in writable if r.changed)
        ctx["changing_teams"] = len({r.run.team_id for r in writable if r.changed})
        ctx["map_updates"] = self.map_updates
        ctx["chosen_maps"] = len(options["maps"])
        ctx["on_purpose"] = options["judged"] or options["run_ids"] is not None
        ctx["include_signed"] = options["include_signed"]
        ctx["judged"] = options["judged"]
        ctx["run_ids"] = options["run_ids"] or []
        ctx["reason_max"] = rescore.REASON_MAX
        if ctx["active_rule_set"]:
            rule_set = ctx["active_rule_set"]
            ctx["rules_hash"] = version_hash(rule_set.definition, rule_set.layout)
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        try:
            current = rule_set_for(stage)
            if request.POST.get("rules_hash") != version_hash(current.definition, current.layout):
                messages.error(
                    request,
                    "The rules changed since this page was opened; check the list again.",
                )
                return redirect(request.path)
            reason = request.POST.get("reason", "").strip()
            if not reason or len(reason) > rescore.REASON_MAX:
                return self.render_to_response(
                    self.get_context_data(
                        reason=reason,
                        reason_error=f"Say why, in at most {rescore.REASON_MAX} characters.",
                    ),
                    status=400,
                )
            options = self._options()
            count = rescore.apply(stage, user=request.user, reason=reason, **options)
        except NoRuleSet:
            messages.error(request, "This stage has no scoring rules yet.")
            return redirect(self.page_url())
        updated = [u["map"] for u in self.map_updates if u["chosen"]]
        for map_row in updated:  # the map keeps its geometry and elements; only its types change
            embed.save_updated_types(map_row, user=request.user, reason=reason)
        messages.success(
            request,
            f"Re-scored {count} run{'s' if count != 1 else ''}."
            + (
                f" Updated the types of {len(updated)} map{'s' if len(updated) != 1 else ''}."
                if updated
                else ""
            ),
        )
        return redirect(
            "rescue:stage", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


def rules_card(stage, caps) -> dict | None:
    """The Rules card of a run stage's page, for staff who can configure the league (None for
    everyone else): ``url`` is the editor of the stage's rule set. Without readable rules its
    ``rule_set`` is None and ``url`` the stage's rules address, where staff choose one."""
    if "league.configure" not in caps:
        return None
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    try:
        rule_set = rule_set_for(stage)
    except NoRuleSet:
        url = reverse("rescue:stage_rules", kwargs=kwargs)
        return {"rule_set": None, "stale_runs": 0, "url": url, "can_configure": True}
    return {
        "rule_set": rule_set,
        "stale_runs": rescore.stale_count(stage),
        "url": reverse("rescue:rule_set_edit", kwargs={**kwargs, "rule_set": rule_set.pk}),
        "can_configure": True,
    }
