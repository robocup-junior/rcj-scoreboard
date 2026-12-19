"""The stage's judge screen designer (spec D106 to D112): a page of its own, opened from the Judge
screen tile of the stage. The page is drawn by ``static/js/judge/designer*.js`` from the JSON this
view embeds; ``StageJudgeScreenDataView`` answers its previews (the bundle, links and Checks of
an unsaved draft) and its Save. Who may open it: whoever may open the stage's Rules page."""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue.judge import designer_save, designer_state, flow_graph, screen
from rescue.judge.models import RescueJudgeScreenTemplate
from rescue.rules.service import NoRuleSet, rule_set_for
from rescue.views.guards import _require_map_stage, _require_rescue_stage


class _StageMixin(CapabilityRequiredMixin, StageScopedMixin):
    required_caps = Cap.LEAGUE_CONFIGURE

    def _stage(self):
        return _require_map_stage(_require_rescue_stage(self.stage))

    def elements_url(self, stage) -> str:
        """Where the stage's own element types are edited: the Element types tab of its first map's
        builder, or the Maps page while the stage has no map."""
        kwargs = {"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
        first = stage.rescue_maps.order_by("pk").first()
        if first is None:
            return reverse("rescue:stage_maps", kwargs=kwargs)
        return reverse("rescue:stage_map_element_types", kwargs={**kwargs, "map_pk": first.pk})

    def stage_url(self, name: str) -> str:
        stage = self._stage()
        return reverse(
            name,
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )


class StageJudgeScreenView(TournamentLockedPostMixin, _StageMixin, TemplateView):
    """The designer page. A posted ``apply`` (a library template chosen from the ⋯ menu) or
    ``update`` (the template this screen came from, changed since) replaces the presentation."""

    template_name = "rescue/judge/designer.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self._stage()
        ctx.update(tournament=self.tournament, league=stage.league, stage=stage)
        try:
            rule_set = rule_set_for(stage)
        except NoRuleSet:
            ctx["rule_set"] = None
            ctx["rules_url"] = self.stage_url("rescue:stage_rules")
            return ctx
        row = screen.for_stage(stage)
        targets = screen.targets_for(stage)
        ctx.update(
            rule_set=rule_set,
            template=row.template,
            update_available=screen.update_available(row),
            changes=designer_save.template_changes(row, targets)
            if screen.update_available(row)
            else [],
            templates=RescueJudgeScreenTemplate.objects.filter(
                tournament__isnull=True, league_type=stage.stage_type
            ),
            rules_url=self.stage_url("rescue:stage_rules"),
            design=self.design(stage, rule_set, row),
        )
        return ctx

    def design(self, stage, rule_set, row) -> dict:
        """The one JSON the page's script starts from (``#jd-data``)."""
        return {
            **designer_state.state(stage),
            "flow_palette": flow_graph.palette(),
            "tokens": designer_save.tokens(row, rule_set),
            "kept": designer_save.kept_controls(stage, rule_set),
            "shared": rule_set.stage_links.count(),
            "readonly": self.tournament.is_archived,
            "csrf": get_token(self.request),
            "stage_name": stage.name,
            "rule_set_name": rule_set.name,
            "urls": {
                "data": self.stage_url("rescue:stage_judge_screen_data"),
                "flow_graph": self.stage_url("rescue:stage_judge_screen_data"),
                "rules": self.stage_url("rescue:stage_rules"),
                "elements": self.elements_url(stage),
                "stage": self.stage_url("rescue:stage"),
            },
        }

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        try:
            row = screen.for_stage(stage)
        except NoRuleSet:
            raise Http404 from None
        action = request.POST.get("action")
        if action == "update" and row.template is not None:
            template = row.template
        elif action == "apply":
            pk = request.POST.get("template", "")
            template = get_object_or_404(
                RescueJudgeScreenTemplate,
                pk=int(pk) if pk.isascii() and pk.isdigit() else 0,
                tournament__isnull=True,
                league_type=stage.stage_type,
            )
        else:
            raise Http404
        try:
            changed = designer_save.apply_template(stage, template)
        except designer_save.Refused as refused:
            messages.error(request, f"The judge screen was not changed: {refused.message}")
            return redirect(request.path)
        messages.success(request, f"The judge screen now follows {template.name}.")
        if changed:
            messages.warning(
                request,
                "Its score actions changed the rules' score rules. Re-score the runs from the Rules page.",
            )
        return redirect(request.path)


def _pk(value) -> int | None:
    """The posted map id as a number, None for anything else (the stage's first map then)."""
    text = str(value)
    return int(text) if text.isascii() and text.isdigit() else None


def json_body(request) -> dict | None:
    """The request's JSON object, or None when the body is not one."""
    try:
        payload = json.loads(request.body)
    except ValueError, RecursionError:
        return None
    return payload if isinstance(payload, dict) else None


class StageJudgeScreenDataView(TournamentLockedPostMixin, _StageMixin, View):
    """The designer's JSON: ``{"action": "preview" | "save", "layout", "controls", "tokens"}``."""

    http_method_names = ["post", "options"]

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        if (
            request.content_type == "application/x-www-form-urlencoded"
        ):  # the Flow tab's graph editor
            answer, status = flow_graph.handle(
                request.POST, lambda posted: self.checks_of(stage, posted)
            )
            return JsonResponse(answer, status=status)
        payload = json_body(request)
        if payload is None:
            return JsonResponse({"error": "That request could not be read."}, status=400)
        try:
            rule_set = rule_set_for(stage)
            if payload.get("action") == "save":
                saved = designer_save.save(stage, payload)
                return JsonResponse(
                    {
                        "ok": True,
                        "saved_at": saved.saved_at,
                        "scores_changed": saved.scores_changed,
                        "tokens": saved.tokens,
                        "rescore": designer_save.rescore_steps(
                            rule_set,
                            clock_stage=stage if saved.clock_changed else None,
                            rules_changed=saved.rules_changed,
                        )
                        if saved.scores_changed
                        else [],
                    }
                )
            if payload.get("action") == "preview":
                return JsonResponse(self.preview(stage, payload))
        except designer_save.Refused as refused:
            return JsonResponse({"error": refused.message}, status=refused.status)
        except NoRuleSet:
            return JsonResponse({"error": "This stage has no scoring rules yet."}, status=400)
        return JsonResponse({"error": "That request could not be read."}, status=400)

    @staticmethod
    def preview(stage, payload: dict) -> dict:
        draft = designer_save.read_draft(stage, payload)
        return designer_state.state(
            stage,
            {
                "layout": draft.layout,
                "controls": draft.controls,
                "score_rules": draft.score_rules,
                "blocked": draft.blocked,
            },
            map_pk=_pk(payload.get("map")),
        )

    def checks_of(self, stage, payload: dict) -> list[dict]:
        """The Checks of a posted draft; none when the server refuses the draft (the designer says why itself)."""
        try:
            return self.preview(stage, payload)["checks"]
        except designer_save.Refused, NoRuleSet:
            return []
