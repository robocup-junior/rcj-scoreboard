"""The referee planner pages (#382 S4): set up a run, preview the draft, apply it."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext
from django.views import View

from core.mixins import CapabilityRequiredMixin
from core.models import Stage
from core.roles import Cap, Sport
from core.web.widgets import PickList
from soccer.importance import why_text
from soccer.models import RefereePlanDraft
from soccer.refplan import quick_solver_status, solver_status
from soccer.refplan.apply import MovesNeedConfirmation, apply_draft
from soccer.refplan.snapshot import SCOPE_DAY, SCOPE_STAGE, default_plan_day
from soccer.refplan.solve import (
    MAX_SCOPE_MATCHES,
    PlanBusy,
    PlanTooBig,
    run_plan,
    unrated_warning,
)
from soccer.schedule import warnings as registry


def _shown_row(row: dict) -> dict:
    """A stored match of a draft, with its start as a time (the page shows it in the tournament's
    zone) and its reason and roles in the reader's language."""
    roles = {
        "main": pgettext("referee role", "main"),
        "assistant": pgettext("referee role", "assistant"),
        "reserve": pgettext("referee role", "reserve"),
    }
    return {
        **row,
        "starts": parse_datetime(row["start"]),
        "why": why_text(row["why"]),
        "current": [{**r, "role": roles[r["role"]]} for r in row["current"]],
        "proposed": [{**r, "role": roles[r["role"]]} for r in row["proposed"]],
    }


class PlanForm(forms.Form):
    scope = forms.ChoiceField(
        # Whole-event planning waits for the background worker (#184): a solve has to fit in
        # one request, so the host plans a day or a stage at a time.
        choices=[
            (SCOPE_DAY, gettext_lazy("One day")),
            (SCOPE_STAGE, gettext_lazy("One stage")),
        ],
        initial=SCOPE_DAY,
        widget=forms.RadioSelect,
    )
    date = forms.DateField(
        required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    stage = forms.ModelChoiceField(
        queryset=Stage.objects.none(),
        required=False,
        blank=True,  # keeps the none row (Django drops empty_label for a radio widget)
        widget=PickList(single=True, label=gettext_lazy("Stage")),
    )
    mode = forms.ChoiceField(
        choices=[
            (
                RefereePlanDraft.Mode.FILL,
                gettext_lazy("Fill gaps: keep every referee already assigned, only add"),
            ),
            (
                RefereePlanDraft.Mode.REPLAN,
                gettext_lazy(
                    "Re-plan: may move assigned referees that are not pinned (asks first)"
                ),
            ),
        ],
        initial=RefereePlanDraft.Mode.FILL,
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stage"].queryset = Stage.objects.filter(
            league__tournament=tournament, league_app="soccer"
        ).select_related("league")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("scope") == SCOPE_DAY and not cleaned.get("date"):
            self.add_error("date", _("Choose the day."))
        if cleaned.get("scope") == SCOPE_STAGE and not cleaned.get("stage"):
            self.add_error("stage", _("Choose the stage."))
        return cleaned

    def scope_json(self) -> dict:
        kind = self.cleaned_data["scope"]
        if kind == SCOPE_DAY:
            return {"kind": kind, "date": self.cleaned_data["date"].isoformat()}
        if kind == SCOPE_STAGE:
            return {"kind": kind, "stage_id": self.cleaned_data["stage"].pk}
        raise ValueError(kind)


class _PlanMixin(CapabilityRequiredMixin):
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER

    def plan_url(self) -> str:
        return reverse("soccer:referee_plan", kwargs={"slug": self.tournament.slug})

    def draft(self) -> RefereePlanDraft:
        return get_object_or_404(
            RefereePlanDraft, pk=self.kwargs["draft_pk"], tournament=self.tournament
        )


# The solve can take 20 s and writes only the draft: no transaction around it.
@method_decorator(transaction.non_atomic_requests, name="dispatch")
class RefereePlanView(_PlanMixin, View):
    template_name = "soccer/referee_plan.html"

    def render_page(self, request, form, status=200):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "form": form,
                "solver": quick_solver_status(),
                "max_matches": MAX_SCOPE_MATCHES,
                # ``result`` is the whole proposal (per match, per referee): the list needs none of it.
                "drafts": RefereePlanDraft.objects.filter(tournament=self.tournament).defer(
                    "result"
                )[:5],
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        initial = {"scope": SCOPE_DAY, "date": default_plan_day(self.tournament)}
        return self.render_page(request, PlanForm(tournament=self.tournament, initial=initial))

    def post(self, request, *args, **kwargs):
        status = solver_status()
        form = PlanForm(request.POST, tournament=self.tournament)
        if not status.available:
            messages.error(request, status.reason)
            return self.render_page(request, form, status=503)
        if not form.is_valid():
            return self.render_page(request, form, status=400)
        try:
            draft = run_plan(
                self.tournament,
                form.scope_json(),
                form.cleaned_data["mode"],
                actor=request.user,
            )
        except PlanBusy as exc:
            messages.error(request, str(exc))
            return self.render_page(request, form, status=409)
        except PlanTooBig as exc:
            messages.error(request, str(exc))
            return self.render_page(request, form, status=400)
        return redirect(
            reverse(
                "soccer:referee_plan_preview",
                kwargs={"slug": self.tournament.slug, "draft_pk": draft.pk},
            )
        )


class RefereePlanPreviewView(_PlanMixin, View):
    template_name = "soccer/referee_plan_preview.html"

    def get(self, request, *args, **kwargs):
        draft = self.draft()
        rows = list(draft.result.get("matches", {}).items())
        rows = [(pk, _shown_row(row)) for pk, row in rows]
        changes = [(pk, row) for pk, row in rows if row["add"] or row["remove"]]
        unchanged = [(pk, row) for pk, row in rows if not (row["add"] or row["remove"])]
        referees = sorted(
            ({**row, "referee": int(pk)} for pk, row in draft.result.get("referees", {}).items()),
            key=lambda r: (-r["matches"], r["name"]),
        )
        unrated = draft.result.get("unrated")
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "draft": draft,
                # A draft from before ``unrated`` was stored has only the sentence.
                "warnings": [unrated_warning(unrated)]
                if unrated
                else draft.result.get("warnings", []),
                "changes": changes,
                "unchanged": unchanged,
                "referees": referees,
                "moves": draft.result.get("moves", 0),
                "moves_lines": [registry.referee_moves(draft.result.get("moves", 0))],
                "found": draft.solver_status in ("OPTIMAL", "FEASIBLE"),
                "optimal": draft.solver_status == "OPTIMAL",
            },
        )


class RefereePlanApplyView(_PlanMixin, View):
    def post(self, request, *args, **kwargs):
        draft = self.draft()
        plan = draft.result.get("matches", {})
        confirm_all = request.POST.get("confirm_all") == "1"
        if request.POST.get("all") or confirm_all:
            chosen = [pk for pk, row in plan.items() if row["add"] or row["remove"]]
        else:
            chosen = [pk for pk in request.POST.getlist("match") if pk in plan]
        preview = reverse(
            "soccer:referee_plan_preview",
            kwargs={"slug": self.tournament.slug, "draft_pk": draft.pk},
        )
        if not chosen:
            messages.error(request, _("Tick at least one match to apply."))
            return redirect(preview)
        try:
            outcome = apply_draft(
                draft,
                chosen,
                request.user,
                confirm_moves=request.POST.get("confirm_moves") == "on" or confirm_all,
            )
        except MovesNeedConfirmation as exc:
            messages.error(
                request,
                f"{exc} {_('Choose Apply selected anyway or Apply all anyway.')}",
            )
            return redirect(preview)
        if outcome.applied:
            messages.success(
                request,
                ngettext(
                    "Applied to %(n)s match: %(added)s assigned, %(removed)s removed.",
                    "Applied to %(n)s matches: %(added)s assigned, %(removed)s removed.",
                    len(outcome.applied),
                )
                % {
                    "n": len(outcome.applied),
                    "added": outcome.created,
                    "removed": outcome.deleted,
                },
            )
        for code, why in outcome.refused:
            messages.warning(
                request,
                _("%(match)s was not changed. %(reason)s") % {"match": code, "reason": why},
            )
        return redirect(preview if outcome.refused else self.plan_url())
