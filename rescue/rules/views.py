"""Pages of the rule sets: the tournament's Rule sets tab, the site library, the editor, and a
stage's rules (choose another rule set, re-score).

Library and copies share one list template and one editor, as in the other template libraries
(docs/DESIGN.md, "Template library tab")."""

from __future__ import annotations

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap, Sport
from core.shorturl import SiteAdminRequiredMixin
from rescue.rules import editor, library, rescore
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.service import NoRuleSet, rule_set_for
from rescue.views.guards import _require_rescue_stage, _require_run_stage


def _used_counts(rows):
    return dict(
        RescueStageRules.objects.filter(rule_set__in=rows)
        .values("rule_set")
        .annotate(n=Count("id"))
        .values_list("rule_set", "n")
    )


class RuleSetListMixin:
    """The list of the Rule sets tab and of the site library page (``tournament`` None)."""

    template_name = "rescue/rule_sets.html"
    tournament_scope = None

    def list_context(self):
        tournament = self.tournament_scope
        mine = []
        if tournament is not None:
            rows = list(
                RescueRuleSet.objects.filter(tournament=tournament, archived=False).select_related(
                    "source"
                )
            )
            used = _used_counts(rows)
            mine = [
                {"rule_set": r, "used": used.get(r.pk, 0), "url": self.edit_url(r)} for r in rows
            ]
        copied = {}
        if tournament is not None:
            copied = {
                r["rule_set"].source_id: r["rule_set"] for r in mine if r["rule_set"].source_id
            }
        lib = [
            {"rule_set": r, "copy": copied.get(r.pk), "original_url": self.library_edit_url(r)}
            for r in library.library_rows()
        ]
        return {"mine": mine, "library": lib, "scope": tournament}

    def edit_url(self, row):
        raise NotImplementedError

    def library_edit_url(self, row):
        return reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})


class RuleSetsView(
    TournamentLockedPostMixin, RuleSetListMixin, CapabilityRequiredMixin, TemplateView
):
    """The tournament's Rule sets tab: its own copies, and the library to copy from."""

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
        action = request.POST.get("action")
        pk = request.POST.get("rule_set")
        if action == "copy_library":
            site = get_object_or_404(library.library_rows(), pk=pk)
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
        return redirect("rescue:rule_sets", slug=self.tournament.slug)


class LibraryView(SiteAdminRequiredMixin, RuleSetListMixin, TemplateView):
    """The site library: load the bundled rule sets, open one to edit."""

    def edit_url(self, row):
        return self.library_edit_url(row)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            self.list_context(), is_site_admin=True, base_template="documents/_site_frame.html"
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "load":
            raise Http404
        written = library.load_bundled()
        messages.success(request, f"Loaded the bundled rule sets ({written} added or updated).")
        return redirect("rescue_rules:library")


class EditorMixin:
    """One rule set in one page: a card per item, saved one card at a time."""

    template_name = "rescue/rule_set_editor.html"

    def rule_set(self) -> RescueRuleSet:
        raise NotImplementedError

    def list_url(self) -> str:
        raise NotImplementedError

    def page(self, rule_set, *, error="", posted=None, posted_at=None, status=200):
        ctx = self.get_context_data(
            rule_set=rule_set,
            sections=editor.sections(rule_set.definition, rule_set.league_type, posted, posted_at),
            assembly=editor.ASSEMBLY,
            error=error,
            list_url=self.list_url(),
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
            new = editor.apply(rule_set.definition, data)
        except editor.CardError as exc:
            return self.page(rule_set, error=str(exc), posted=data, posted_at=at, status=400)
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
    TournamentLockedPostMixin, CapabilityRequiredMixin, StageScopedMixin, TemplateView
):
    """A run stage's rules: which rule set it scores with (choose another copy of its league)."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/stage_rules.html"

    def _stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self._stage()
        try:
            current = rule_set_for(stage)
        except NoRuleSet:
            current = None
        choices = RescueRuleSet.objects.filter(
            tournament=self.tournament,
            league_type=stage.stage_type,
            kind=RescueRuleSet.Kind.STANDARD,
            archived=False,
        )
        ctx.update(
            tournament=self.tournament,
            league=stage.league,
            stage=stage,
            current=current,
            stale=sorted(rescore.stale_counts(stage).items()) if current else [],
            choices=[(r.pk, f"{r.name} ({r.get_kind_display()}, {r.year})") for r in choices],
            rule_sets_url=reverse("rescue:rule_sets", kwargs={"slug": self.tournament.slug}),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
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
        return redirect(
            "rescue:stage", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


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
