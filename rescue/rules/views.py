"""Pages of the rule sets: the tournament's rule set list, the site library, the editor, and a
stage's rules (choose another rule set, re-score).

Library and copies share one list template and one editor, as in the other template libraries
(docs/DESIGN.md, "Template library tab")."""

from __future__ import annotations

import datetime
from functools import cached_property

from django.contrib import messages
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.mixins import (
    CapabilityRequiredMixin,
    SiteAdminRequiredMixin,
    StageScopedMixin,
    TournamentLockedPostMixin,
)
from core.roles import Cap
from core.rule_graph import model as graph_model
from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.editor_views import EditorMixin
from core.web.nav import append_next
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from rescue.elements import embed
from rescue.models import RescueRun
from rescue.rules import library, preview, rescore
from rescue.rules.library import library_rows
from rescue.rules.models import RescueRuleSet, RescueStageRules, version_hash
from rescue.rules.service import NoRuleSet, rule_set_for, unusable_reason, wanted_variant
from rescue.views.guards import _require_rescue_stage, _require_run_stage

SITE_RULE_SETS_LIST = "rescue_rule_sets_site"
LEAGUE_TYPES = [(value, label) for value, label in RescueRuleSet.League.choices]


def posted_pk(request) -> int:
    """The posted ``rule_set`` id; 0 (no such row, so a 404) for anything that is not a number."""
    value = request.POST.get("rule_set", "")
    return int(value) if value.isascii() and value.isdigit() else 0


class RuleSetListMixin:
    """The rule set list (this tournament's copies and the library, shaped like the
    Checklists tab) and of the site library page (``tournament_scope`` None)."""

    template_name = "rescue/rule_sets.html"
    tournament_scope = None
    fixed: dict = {}  # tournament lists only: league_type, variant and kind the page is for

    def used_by(self, rows):
        """``{rule set pk: [{"name", "url", "here"}]}``: the stages that score with each of
        ``rows``, each linked to its Rules page (``here``: the page's own stage)."""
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
        here = self.request.get_full_path()
        return {
            "rows": [
                {
                    "rule_set": r,
                    "url": append_next(self.edit_url(r), here),
                    "users": used.get(r.pk, []),
                    "user_names": ", ".join(u["name"] for u in used.get(r.pk, [])),
                    "scored_runs": r.pk in scored,
                }
                for r in rows
            ],
            "library": [
                {
                    "rule_set": r,
                    "copy": copies.get(r.pk),
                    "copy_url": append_next(self.edit_url(copies[r.pk]), here)
                    if r.pk in copies
                    else "",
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
                choices=(("type", _("League"), types),),
            ),
        }

    def list_context(self):
        base = {"scope": self.tournament_scope, "new_for_choices": LEAGUE_TYPES, "new_for": "line"}
        if self.fixed:
            base["fixed_label"] = RescueRuleSet.League(self.fixed["league_type"]).label
        if self.tournament_scope is None:
            return {**base, **self.site_context()}
        return {**base, **self.tournament_context(), "archived": self.tournament_scope.is_archived}

    def apply_action(self, request, back):
        """A posted action of the tournament's rule set list (create, copy_library, copy, update,
        delete); ``back`` is the response that shows the list again."""
        action = request.POST.get("action", "create")
        pk = posted_pk(request)
        if action == "create":
            self.create_rule_set(request, self.tournament)
            return back
        if action == "copy_library":
            site = get_object_or_404(library_rows().filter(**self.fixed), pk=pk)
            copy = library.copy_to_tournament([site], self.tournament)[0]
            messages.success(
                request, _("Copied %(name)s as %(copy)s.") % {"name": site.name, "copy": copy.name}
            )
            return back
        # Only a rule set this page lists: the stage's league type, variant and kind.
        row = get_object_or_404(
            RescueRuleSet, pk=pk, tournament=self.tournament, archived=False, **self.fixed
        )
        if action == "copy":
            copy = library.copy_one(row, self.tournament, link=False)
            copy.source = row.source
            copy.save(update_fields=["source"])
            messages.success(request, _("Copied as %(name)s.") % {"name": copy.name})
        elif action == "update":
            if row.source is None:
                raise Http404
            reason = unusable_reason(row.source.definition) if library.used_by(row) else None
            if reason:  # a stage scores with this rule set: never swap in rules that cannot score
                messages.error(
                    request,
                    _(
                        "%(name)s is used by a stage and the library's rules cannot score runs "
                        "yet: %(reason)s. It was left as it is."
                    )
                    % {"name": row.name, "reason": reason},
                )
            else:
                library.update_from_library(row)
                messages.success(
                    request,
                    _("%(name)s now has the library's rules. Nothing was re-scored.")
                    % {"name": row.name},
                )
        elif action == "delete":
            if library.used_by(row):
                messages.error(
                    request,
                    _("%(name)s is used by a stage and cannot be deleted.") % {"name": row.name},
                )
            elif RescueRun.objects.filter(rule_version__rule_set=row).exists():
                messages.error(
                    request,
                    _(
                        "%(name)s scored runs, so it cannot be deleted. Those runs keep the rules "
                        "they were scored with."
                    )
                    % {"name": row.name},
                )
            else:
                row.delete()
                messages.success(request, _("Rule set deleted."))
        else:
            raise Http404
        return back

    def create_rule_set(self, request, tournament):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        league_type = self.fixed.get("league_type") or request.POST.get("league_type")
        if not name or league_type not in dict(LEAGUE_TYPES):
            messages.error(request, _("Give the new rule set a name and a league."))
            return None
        taken = RescueRuleSet.objects.filter(tournament=tournament, name=name, archived=False)
        if tournament is None and name in library.bundled_names():
            messages.error(
                request,
                _("%(name)s is a bundled rule set's name. Choose another name.") % {"name": name},
            )
            return None
        if taken.exists():
            messages.error(
                request, _("There is already a rule set called %(name)s.") % {"name": name}
            )
            return None
        row = RescueRuleSet.objects.create(
            tournament=tournament,
            name=name,
            league_type=league_type,
            variant=self.fixed.get("variant", ""),
            kind=self.fixed.get("kind", RescueRuleSet.Kind.STANDARD),
            year=datetime.date.today().year,
            definition=graph_model.empty_graph(league_type, name),
        )
        messages.success(request, _("Created the rule set %(name)s.") % {"name": row.name})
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
            messages.success(
                request,
                _("Loaded the bundled rule sets (%(count)s added or updated).")
                % {"count": written},
            )
        elif action == "delete":
            row = get_object_or_404(library_rows(), pk=posted_pk(request))
            copies = library.delete_row(row)
            text = _("Deleted %(name)s.") % {"name": row.name}
            if copies:
                text += " " + ngettext(
                    "%(count)s tournament copy keeps its rules.",
                    "%(count)s tournament copies keep their rules.",
                    copies,
                ) % {"count": copies}
            messages.success(request, text)
        else:
            return HttpResponseBadRequest(_("Unknown action."))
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
        return _("Saved. Runs already scored keep the rules they were scored with.")


class RuleSetEditView(
    TournamentLockedPostMixin,
    RescueEditorMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A tournament's rule set, opened from a stage's Rules page."""

    required_caps = Cap.LEAGUE_CONFIGURE
    # Only save and try write; pop-ups and check read only.
    locked_post_actions = ("save", "try")

    def _stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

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

    def rules_url(self):
        stage = self._stage()
        return reverse(
            "rescue:stage_rules",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )

    def list_url(self):
        return self.rules_url()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            tournament=self.tournament,
            stage=self._stage(),
            rules_url=self.rules_url(),
            base_template="tournament/_base_tournament.html",
        )
        return ctx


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
    RuleSetListMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A run stage's rules on one page, three cards: In use (the active rule set, its inputs, Edit,
    Re-score), From this tournament (its rule sets that fit, with "Use for this stage") and From
    the library. An old ``?tab=`` is ignored."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/stage_rules.html"
    with_lists = True  # the re-score page needs no rule set lists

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

    def page_url(self):
        stage = self._stage()
        return reverse(
            "rescue:stage_rules",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )

    def edit_url(self, row):
        stage = self._stage()
        return reverse(
            "rescue:rule_set_edit",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
                "rule_set": row.pk,
            },
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self._stage()
        try:
            current = rule_set_for(stage)
        except NoRuleSet:
            current = None
        link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
        ctx.update(
            old_format_rule_set=link.rule_set if link and current is None else None,
            tournament=self.tournament,
            league=stage.league,
            stage=stage,
            active_rule_set=current,
            is_site_admin=self.request.user.is_superuser,
        )
        if self.with_lists:
            ctx.update(
                self.list_context(),
                tournament_title=_("From this tournament"),
                library_title=_("From the library"),
                usable_type=stage.stage_type,
            )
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

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        if request.POST.get("action") != "use":
            return self.apply_action(request, redirect(self.page_url()))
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
                _(
                    "%(name)s cannot score runs yet: %(reason)s. Open it in the editor and fix it "
                    "first."
                )
                % {"name": row.name, "reason": reason},
            )
            return redirect(self.page_url())
        RescueStageRules.objects.update_or_create(stage=stage, defaults={"rule_set": row})
        messages.success(
            request,
            _("%(stage)s now scores with %(name)s. Nothing was re-scored.")
            % {"stage": stage.name, "name": row.name},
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
                    _("The rules changed since this page was opened; check the list again."),
                )
                return redirect(request.path)
            reason = request.POST.get("reason", "").strip()
            if not reason or len(reason) > rescore.REASON_MAX:
                return self.render_to_response(
                    self.get_context_data(
                        reason=reason,
                        reason_error=_("Say why, in at most %(count)s characters.")
                        % {"count": rescore.REASON_MAX},
                    ),
                    status=400,
                )
            options = self._options()
            count = rescore.apply(stage, user=request.user, reason=reason, **options)
        except NoRuleSet:
            messages.error(request, _("This stage has no scoring rules yet."))
            return redirect(self.page_url())
        updated = [u["map"] for u in self.map_updates if u["chosen"]]
        for map_row in updated:  # the map keeps its geometry and elements; only its types change
            embed.save_updated_types(map_row, user=request.user, reason=reason)
        text = ngettext("Re-scored %(count)s run.", "Re-scored %(count)s runs.", count) % {
            "count": count
        }
        if updated:
            text += " " + ngettext(
                "Updated the types of %(count)s map.",
                "Updated the types of %(count)s maps.",
                len(updated),
            ) % {"count": len(updated)}
        messages.success(request, text)
        return redirect(
            "rescue:stage", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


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
        return {"rule_set": None, "stale_runs": 0, "can_configure": True}
    return {
        "rule_set": rule_set,
        "stale_runs": rescore.stale_count(stage),
        "can_configure": True,
    }
