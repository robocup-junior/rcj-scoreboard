"""Shared plumbing of the Rescue judge views.

:class:`JudgeRunViewBase` is the common base of
:class:`rescue.judging_line.RescueRunJudgeLineView`,
:class:`rescue.judging_maze.RescueRunJudgeMazeView` and
:class:`rescue.judging_simulation.RescueSimulationJudgeView`.
"""

from __future__ import annotations

import json

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue.models import MAP_STAGE_TYPES, RescueMap, RescueRun
from rescue.run_writes import LOCKED_JUDGE_RUN_STATUSES, JudgeRunLocked, lock_run_for_judging
from rescue.views import _require_rescue_stage
from rescue.workflow import JudgeCompletionForm


def _map_count(value):
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0


class JudgeRunViewBase(CapabilityRequiredMixin, StageScopedMixin, View):
    """Shared GET/POST plumbing of the Line, Maze and Simulation judge views.

    Same permission/scoping as :class:`rescue.views.RescueRunEditView`
    (``Cap.RESULTS_ENTER`` + ``StageScopedMixin``, run looked up
    scoped to the resolved stage) plus the ``LOCKED_JUDGE_RUN_STATUSES``
    guard of :mod:`rescue.run_writes`, checked under a row lock on POST.
    Subclasses set ``template_name``/``stage_type``/``judge_url_name`` and
    implement ``_score`` and ``_context``.
    """

    required_caps = Cap.RESULTS_ENTER

    stage_type: str
    judge_url_name: str

    def _get_stage(self):
        stage = _require_rescue_stage(self.stage)
        if stage.stage_type != self.stage_type:
            raise Http404
        return stage

    def _judge_redirect(self, stage, run):
        return redirect(
            self.judge_url_name,
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            run_pk=run.pk,
        )

    def get(self, request, *args, **kwargs):
        stage = self._get_stage()
        run = get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)
        return render(request, self.template_name, self._context(stage, run))

    def post(self, request, *args, **kwargs):
        stage = self._get_stage()
        try:
            with transaction.atomic():
                run = lock_run_for_judging(stage, self.kwargs["run_pk"])
                if run.map_id:
                    run.map = RescueMap.objects.select_for_update().get(pk=run.map_id)
                    if not run.map.is_finished:
                        messages.error(request, "This map is Draft. Mark it Ready before judging.")
                        return self._judge_redirect(stage, run)
                if stage.stage_type in MAP_STAGE_TYPES:
                    self.completion_form = JudgeCompletionForm(
                        request.POST, run=run, signing=request.POST.get("action") == "sign"
                    )
                    if not self.completion_form.is_valid():
                        return render(
                            request, self.template_name, self._context(stage, run), status=400
                        )
                return self._score(request, stage, run)
        except JudgeRunLocked as locked:
            return self._locked_response(request, stage, locked.run)

    def _locked_response(self, request, stage, run):
        messages.error(request, "This run is locked and can no longer be judged.")
        return self._judge_redirect(stage, run)

    def _load_payload(self, request):
        """The posted judge log as a dict, or ``None`` if it is not a JSON object."""
        try:
            payload = json.loads(request.POST.get("judge_log_json") or "{}")
        except TypeError, ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    def _save_scored(self, request, stage, run, **fields):
        """Set ``fields`` on ``run``, mark it SCORED and redirect to the run list."""
        for name, value in fields.items():
            setattr(run, name, value)
        run.status = RescueRun.Status.SCORED
        completion = getattr(self, "completion_form", None)
        if completion is not None:
            run.time_seconds = completion.cleaned_data["time_seconds"]
            fields["time_seconds"] = run.time_seconds
            if request.POST.get("action") == "sign":
                run.status = RescueRun.Status.SIGNED
                run.judge_log["confirmation"] = {
                    "team": True,
                    "referee": True,
                    "referee_user_id": request.user.pk,
                    "time_seconds": run.time_seconds,
                }
        run.save(update_fields=[*fields, "status", "updated_at"])
        messages.success(
            request,
            "Result confirmed and signed."
            if run.status == RescueRun.Status.SIGNED
            else "Run scored.",
        )
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _run_context(self, stage, run, **extra):
        """Template context shared by every judge page, plus ``extra``."""
        if self.request.method == "POST" and "judge_log" in extra:
            payload = self._load_payload(self.request)
            if payload is not None:
                extra["judge_log"] = payload
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES
            or bool(run.map_id and not run.map.is_finished),
            "draft_map": bool(run.map_id and not run.map.is_finished),
            "completion_form": getattr(self, "completion_form", None)
            or JudgeCompletionForm(run=run),
            **extra,
        }
