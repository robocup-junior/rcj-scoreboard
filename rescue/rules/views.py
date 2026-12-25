"""Pages of the rule sets: the tournament's rule set list, the site library, the editor, and a
stage's rules (choose another rule set, re-score).

Library and copies share one list template and one editor, as in the other template libraries
(docs/DESIGN.md, "Template library tab")."""

from __future__ import annotations

import datetime
from functools import cached_property

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, SiteAdminRequiredMixin
from core.roles import Cap
from core.rule_graph import model as graph_model
from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.editor_views import EditorMixin
from core.rule_graph.library_views import GraphLibraryView
from core.web.library_views import LibraryCopyView, library_card
from core.web.nav import append_next
from core.web.post_actions import PostActions
from rescue.elements import embed
from rescue.models import RUN_STAGE_TYPES, RescueRun
from rescue.rules import library, preview, rescore
from rescue.rules.library import LIBRARY
from rescue.rules.models import RescueRuleSet, RescueStageRules, version_hash
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant
from rescue.views.base import RescueStagePage, stage_url

LEAGUE_TYPES = [(value, label) for value, label in RescueRuleSet.League.choices]
#: Why a rule set that scored runs stays (the Delete refusal and the list's disabled Delete).
SCORED_RUNS_REASON = (
    "scored runs, so it cannot be deleted. Those runs keep the rules they were scored with."
)


def create_rule_set(request, tournament, fixed) -> RescueRuleSet | None:
    """The posted new rule set of ``tournament`` (None: the site library) with an empty graph, or
    None after a message that says why there is none. ``fixed``: the league type, variant and kind
    of a stage; without them the league is the posted one."""
    name = " ".join((request.POST.get("name") or "").split())[:120]
    columns = {"league_type": request.POST.get("league_type"), **fixed}
    if not name or columns["league_type"] not in dict(LEAGUE_TYPES):
        messages.error(request, "Give the new rule set a name and a league.")
        return None
    if refusal := LIBRARY.refusal(name, tournament):
        messages.error(request, refusal)
        return None
    row = RescueRuleSet.objects.create(
        tournament=tournament,
        name=name,
        year=datetime.date.today().year,
        definition=graph_model.empty_graph(columns["league_type"], name),
        **columns,
    )
    messages.success(request, f"Created the rule set {row.name}.")
    return row


class LibraryView(GraphLibraryView):
    library = LIBRARY
    list_route = "rescue_rules:library"
    edit_route = "rescue_rules:library_edit"
    copy_route = "rescue_rules:library_copy"
    template_name = "rescue/rule_sets.html"
    list_key = "rescue_rule_sets_site"
    league_param, league_column, leagues = "type", "league_type", LEAGUE_TYPES
    row_param = "rule_set"

    def create(self, request):
        return create_rule_set(request, None, {})

    def kept(self, copies):
        return f"tournament cop{'y keeps its' if copies == 1 else 'ies keep their'} rules."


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


class RuleSetEditView(
    TournamentLockedPostMixin,
    RescueEditorMixin,
    CapabilityRequiredMixin,
    RescueStagePage,
    TemplateView,
):
    """A tournament's rule set, opened from a stage's Rules page."""

    required_caps = Cap.LEAGUE_CONFIGURE
    stage_types = RUN_STAGE_TYPES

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
            league_type=self.stage.stage_type,
            archived=False,
        )

    @property
    def can_try(self):
        return bool(preview.stages_of(self.rule_set()))

    def list_url(self):
        return self.url("rescue:stage_rules")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(rules_url=self.list_url(), base_template="tournament/_base_tournament.html")
        return ctx


class LibraryCopyRuleSetView(LibraryCopyView):
    library = LIBRARY
    edit_route = "rescue_rules:library_edit"


class LibraryEditView(SiteAdminRequiredMixin, RescueEditorMixin, TemplateView):
    problem_card = False

    def get_context_data(self, **kwargs):
        return super().get_context_data(base_template="documents/_site_frame.html", **kwargs)

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet, pk=self.kwargs["pk"], tournament__isnull=True, archived=False
        )

    def list_url(self):
        return reverse("rescue_rules:library")


class StageRulesView(
    TournamentLockedPostMixin,
    PostActions,
    CapabilityRequiredMixin,
    RescueStagePage,
    TemplateView,
):
    """A run stage's rules on one page, three cards: In use (the active rule set, its inputs, Edit,
    Re-score), From this tournament (its rule sets that fit, with "Use for this stage") and From
    the library."""

    required_caps = Cap.LEAGUE_CONFIGURE
    stage_types = RUN_STAGE_TYPES
    template_name = "rescue/stage_rules.html"
    with_lists = True  # the re-score page needs no rule set lists
    default_action = "create"

    @property
    def fixed(self):
        """The rule sets that fit this stage: its league type and variant, main competition."""
        return {
            "league_type": self.stage.stage_type,
            "variant": wanted_variant(self.stage),
            "kind": RescueRuleSet.Kind.STANDARD,
        }

    def page_url(self):
        return self.url("rescue:stage_rules")

    def edit_url(self, row):
        return self.url("rescue:rule_set_edit", rule_set=row.pk)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.stage
        try:
            current = rule_set_for(stage)
        except NoRuleSet:
            current = None
        link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
        ctx.update(
            old_format_rule_set=link.rule_set if link and current is None else None,
            active_rule_set=current,
            is_site_admin=self.request.user.is_superuser,
        )
        if self.with_lists:
            ctx.update(self.list_context())
        if current:
            stale = rescore.stale_count(stage)
            ctx.update(
                version=current.versions.filter(
                    content_hash=version_hash(current.definition, current.layout)
                ).first(),
                stale=stale,
                kept=rescore.older_counts(stage) - stale,
                inputs=judge_inputs(graph_model.read(current.definition)),
                edit_url=append_next(self.edit_url(current), self.request.get_full_path()),
            )
        return ctx

    def used_by(self, rows):
        """``{rule set pk: [{"name", "url", "here"}]}``: the stages that score with each of
        ``rows``, each linked to its Rules page (``here``: the page's own stage)."""
        links = RescueStageRules.objects.filter(rule_set__in=rows).select_related(
            "stage__league__tournament"
        )
        used: dict[int, list[dict]] = {}
        for link in links:
            stage = link.stage
            used.setdefault(link.rule_set_id, []).append(
                {
                    "name": f"{stage.league.abbrev} · {stage.name}",
                    "url": stage_url("rescue:stage_rules", stage),
                    "here": stage == self.stage,
                }
            )
        return used

    def list_context(self):
        rows = list(self._listed().select_related("source"))
        used = self.used_by(rows)
        scored = set(
            RescueRun.objects.filter(rule_version__rule_set__in=rows)
            .values_list("rule_version__rule_set_id", flat=True)
            .distinct()
        )
        here = self.request.get_full_path()
        return {
            "archived": self.tournament.is_archived,
            "fixed_label": RescueRuleSet.League(self.fixed["league_type"]).label,
            "scored_reason": SCORED_RUNS_REASON,
            "rows": [
                {
                    "rule_set": r,
                    "url": append_next(self.edit_url(r), here),
                    "users": used.get(r.pk, []),
                    "scored_runs": r.pk in scored,
                }
                for r in rows
            ],
            "library": library_card(
                LIBRARY.rows().filter(**self.fixed),
                rows,
                {
                    "League": RescueRuleSet.get_league_type_display,
                    "Kind": lambda rule_set: rule_set.kind_label,
                    "Year": lambda rule_set: rule_set.year,
                },
                copy_url=lambda copy: append_next(self.edit_url(copy), here),
                original_url=lambda r: reverse("rescue_rules:library_edit", kwargs={"pk": r.pk}),
            ),
        }

    def _listed(self):
        """The tournament's rule sets this page lists: those that fit the stage."""
        return LIBRARY.rows(self.tournament).filter(**self.fixed)

    def _posted(self, request, rows) -> RescueRuleSet:
        return get_object_or_404(rows, pk=parse_pk(request.POST.get("rule_set")))

    def do_create(self, request):
        create_rule_set(request, self.tournament, self.fixed)
        return redirect(self.page_url())

    def do_copy_library(self, request):
        site = self._posted(request, LIBRARY.rows().filter(**self.fixed))
        copy = LIBRARY.copy(site, self.tournament)
        messages.success(request, f"Copied {site.name} as {copy.name}.")
        return redirect(self.page_url())

    def do_copy(self, request):
        copy = LIBRARY.copy(self._posted(request, self._listed()), self.tournament)
        messages.success(request, f"Copied as {copy.name}.")
        return redirect(self.page_url())

    def do_update(self, request):
        row = self._posted(request, self._listed())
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
            LIBRARY.update(row)
            messages.success(
                request, f"{row.name} now has the library's rules. Nothing was re-scored."
            )
        return redirect(self.page_url())

    def do_delete(self, request):
        row = self._posted(request, self._listed())
        if library.used_by(row):
            messages.error(request, f"{row.name} is used by a stage and cannot be deleted.")
        elif RescueRun.objects.filter(rule_version__rule_set=row).exists():
            messages.error(request, f"{row.name} {SCORED_RUNS_REASON}")
        else:
            row.delete()
            messages.success(request, "Rule set deleted.")
        return redirect(self.page_url())

    def do_use(self, request):
        row = self._posted(request, self._listed())
        if reason := unusable_reason(row.definition):
            messages.error(
                request,
                f"{row.name} cannot score runs yet: {reason}. Open it in the editor and fix it first.",
            )
            return redirect(self.page_url())
        RescueStageRules.objects.update_or_create(stage=self.stage, defaults={"rule_set": row})
        messages.success(
            request, f"{self.stage.name} now scores with {row.name}. Nothing was re-scored."
        )
        return redirect(self.page_url())


class StageRescoreView(StageRulesView):
    """Confirm page of re-scoring: old and new score per run, a required reason, and the choice to
    include signed runs. ``?judged=1`` lists every judged run of the stage, ``?runs=<id>`` (the
    runs ticked on the Runs page) only those; neither: the runs scored with other rules."""

    template_name = "rescue/stage_rescore.html"
    with_lists = False

    def _data(self):
        return self.request.POST if self.request.method == "POST" else self.request.GET

    @cached_property
    def map_updates(self) -> list[dict]:
        """The stage's locked maps whose embedded types changed at their source: ``{"map", "changes",
        "problem", "ticked", "chosen"}``; ``ticked`` is the host's "Update this map's types too, for
        re-scoring" tick, ``chosen`` a tick the map can take (it has no ``problem``)."""
        ticked = {parse_pk(i) for i in self._data().getlist("update_maps")}
        return [
            {
                **c,
                "ticked": c["map"].pk in ticked,
                "chosen": c["map"].pk in ticked and not c["problem"],
            }
            for c in embed.rescore_candidates(self.stage)
        ]

    def _options(self) -> dict:
        data = self._data()
        ids = data.getlist("runs")
        return {
            "run_ids": [pk for pk in map(parse_pk, ids) if pk is not None] if ids else None,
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
        ctx["rows"] = rescore.plan(self.stage, **options) if ctx["active_rule_set"] else []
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
        stage = self.stage
        try:
            current = rule_set_for(stage)
            if request.POST.get("rules_hash") != version_hash(current.definition, current.layout):
                messages.error(
                    request,
                    "The rules changed since this page was opened; check the list again.",
                )
                return redirect(request.path)
            for u in self.map_updates:
                if u["ticked"] and u["problem"]:  # its type changed since the page was opened
                    messages.error(
                        request,
                        f"{u['map'].name} does not fit the changed types: {u['problem']}",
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
        return redirect(self.url("rescue:stage"))


def judge_inputs(graph: dict) -> list[dict]:
    """The judge inputs of a rule graph, in the order they are stored: each node's name and the
    catalogue label of its type."""
    return [
        {"label": n.get("label", ""), "kind": NODE_TYPES[n["type"]].label}
        for n in graph["nodes"]
        if NODE_TYPES.get(n.get("type"), None) and NODE_TYPES[n["type"]].kind == "input"
    ]


def rules_card(stage, caps) -> dict | None:
    """The Rules card of a run stage's page, for staff who can configure the league (None for
    everyone else); its ``rule_set`` is None for a stage without readable rules, so staff can still
    reach the Rules page."""
    if "league.configure" not in caps:
        return None
    try:
        rule_set = rule_set_for(stage)
    except NoRuleSet:
        return {"rule_set": None, "stale_runs": 0}
    return {"rule_set": rule_set, "stale_runs": rescore.stale_count(stage)}
