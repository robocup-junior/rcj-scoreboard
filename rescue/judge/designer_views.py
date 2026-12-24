"""The stage's judge screen designer (spec D106 to D112): a page of its own, opened from the Judge
screen tile of the stage. The page is drawn by ``static/js/judge/designer*.js`` from the JSON this
view embeds; ``StageJudgeScreenDataView`` answers its previews (the bundle, links and Checks of
an unsaved draft) and its Save. Who may open it: whoever may open the stage's rules."""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from core.web.widgets import PickGroup
from rescue.judge import designer_save, designer_state, flow_editor, flow_graph, screen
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


def template_choices(stage) -> list:
    """The Template pick list's rows: the site library's templates and the tournament's own for the
    stage's league type, then the two entries that are not templates."""
    rows = list(screen.templates_for(stage))
    groups = [
        (PickGroup(name), [(t.pk, t.name) for t in rows if bool(t.tournament_id) is own])
        for name, own in (("Site library", False), ("This tournament", True))
    ]
    return [g for g in groups if g[1]] + [
        (
            PickGroup("This screen"),
            [("empty", "Empty judge screen"), ("new", "Save this screen as a new template…")],
        )
    ]


class StageJudgeScreenView(TournamentLockedPostMixin, _StageMixin, TemplateView):
    """The designer page. A posted ``update`` (the template this screen came from, changed since)
    replaces the presentation; choosing another template is a draft the designer makes (the data
    view's ``template``) and Save writes."""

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
        design = self.design(stage, rule_set, row)
        drawn = design["bundle"].get("map") or {}
        ctx.update(
            rule_set=rule_set,
            template=row.template,
            update_available=screen.update_available(row),
            changes=designer_save.template_changes(row, targets)
            if screen.update_available(row)
            else [],
            template_choices=template_choices(stage),
            template_value=str(row.template_id) if row.template_id else "empty",
            rules_url=self.stage_url("rescue:stage_rules"),
            design=design,
            map_choices=[(m["id"], m["name"]) for m in design["maps"]],
            map_value=str(drawn.get("id", "")),
        )
        return ctx

    def design(self, stage, rule_set, row) -> dict:
        """The one JSON the page's script starts from (``#jd-data``)."""
        return {
            **designer_state.state(stage),
            "flow_palette": flow_graph.palette(stage.stage_type),
            "tokens": designer_save.tokens(row, rule_set),
            "template": str(row.template_id) if row.template_id else "empty",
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
        if action != "update" or row.template is None:
            return HttpResponseBadRequest()
        template = row.template
        try:
            posted = {k: request.POST.get(f"token_{k}", "") for k in ("screen", "rules")}
            changed = designer_save.apply_template(stage, template, posted)
        except designer_save.Refused as refused:
            messages.error(request, f"The judge screen was not changed: {refused.message}")
            return redirect(request.path)
        messages.success(request, f"The judge screen now follows {template.name}.")
        if changed:
            messages.warning(
                request,
                "Its score actions changed the rules' score rules. Re-score the runs from the stage's Rules tile.",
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
    """The designer's JSON: ``{"action": "preview" | "save", "layout", "controls", "tokens"}``; ``template``
    (``{"template": <id> | "empty", "layout"}``) answers the presentation that template gives the screen,
    ``save_template`` (``{"name", "layout", "controls"}``) stores the screen as a template of the tournament."""

    http_method_names = ["post", "options"]

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        if (
            request.content_type == "application/x-www-form-urlencoded"
        ):  # the Flow tab's graph editor
            return flow_editor.handle(request.POST, lambda posted: self.state_of(stage, posted))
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
            if payload.get("action") == "template":
                return JsonResponse({"layout": designer_save.template_draft(stage, payload)})
            if payload.get("action") == "save_template":
                made = designer_save.save_as_template(stage, payload)
                return JsonResponse({"ok": True, "id": made.pk, "name": made.name})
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

    def state_of(self, stage, payload: dict) -> dict:
        """The designer's state of a posted draft; empty when the server refuses the draft (the designer says why itself)."""
        try:
            return self.preview(stage, payload)
        except designer_save.Refused, NoRuleSet:
            return {}
