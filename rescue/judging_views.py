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
from inspection.rules import block_message
from rescue.inspection_gate import KIND
from rescue.models import RescueRun
from rescue.rules.service import NoRuleSet, RulesCannotScore, score_run
from rescue.run_writes import (
    LOCKED_JUDGE_RUN_STATUSES,
    InvalidJudgeLog,
    JudgeRunLocked,
    lock_run_for_judging,
)
from rescue.views.guards import _require_rescue_stage


class JudgeRunViewBase(CapabilityRequiredMixin, StageScopedMixin, View):
    """Shared GET/POST plumbing of the Line, Maze and Simulation judge views.

    Same permission/scoping as :class:`rescue.views.runs.RescueRunEditView`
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
                blocks = [b for b in KIND.block(run) if b.blocked]
                if blocks:
                    messages.error(request, f"Inspection: {block_message(blocks)}")
                    return self._judge_redirect(stage, run)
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

    def _score_with_rules(self, request, stage, run, payload):
        """Score ``run`` with its stage's rule set and save it; a refused payload or a stage
        without rules goes back to the judge page with a message."""
        try:
            fields = score_run(run, payload)
        except InvalidJudgeLog:
            messages.error(request, "Judge log was not valid for this map.")
            return self._judge_redirect(stage, run)
        except RulesCannotScore as error:
            messages.error(request, f"The rules cannot score this run: {error.reason}")
            return self._judge_redirect(stage, run)
        except NoRuleSet:
            messages.error(
                request, "This stage has no scoring rules yet. Choose them on the stage page."
            )
            return self._judge_redirect(stage, run)
        return self._save_scored(request, stage, run, **fields)

    def _save_scored(self, request, stage, run, **fields):
        """Set ``fields`` on ``run``, mark it SCORED and redirect to the run list."""
        for name, value in fields.items():
            setattr(run, name, value)
        run.status = RescueRun.Status.SCORED
        run.save(update_fields=[*fields, "status", "updated_at"])
        messages.success(request, "Run scored.")
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _run_context(self, stage, run, **extra):
        """Template context shared by every judge page, plus ``extra``."""
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES,
            **KIND.panel(run, self.staff.caps(stage.league), next_url=self.request.path),
            **extra,
        }
