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

from core.concurrency import posted_token_matches, token_for
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.people.service import JUDGE
from core.roles import Cap
from inspection.rules import block_message
from rescue.inspection_gate import KIND
from rescue.models import MAP_STAGE_TYPES, RescueRun, RunPerson
from rescue.rules.service import NoRuleSet, RulesCannotScore, score_run
from rescue.run_writes import (
    LOCKED_JUDGE_RUN_STATUSES,
    InvalidJudgeLog,
    JudgeRunLocked,
    lock_run_for_judging,
    plan_status,
    set_no_show,
)
from rescue.team_notes import judge_notes
from rescue.views.guards import _require_rescue_stage


class JudgeRunViewBase(CapabilityRequiredMixin, StageScopedMixin, View):
    """Shared GET/POST plumbing of the Line, Maze and Simulation judge views.

    Result staff (``Cap.RESULTS_ENTER``) and the judge seated on the run get in (``StageScopedMixin``,
    run looked up scoped to the resolved stage), with the ``LOCKED_JUDGE_RUN_STATUSES`` guard of
    :mod:`rescue.run_writes`, checked under a row lock on POST.
    Subclasses set ``template_name``/``stage_type``/``judge_url_name`` and
    implement ``_score`` and ``_context`` (``posted``: a refused save's POST data, shown in place of
    the stored log).
    """

    required_caps = Cap.RESULTS_ENTER

    def has_required_role(self, user, tournament) -> bool:
        """Result staff, or the judge seated on this run while they still hold the Rescue judge
        role (as a match's referee enters its result while an active referee,
        ``soccer.permissions.can_edit_match``)."""
        # Filtered by the URL's ids, not ``self.stage``: a stage of another league answers the
        # gate's 403 first, as for anyone without the right.
        return super().has_required_role(user, tournament) or (
            JUDGE in self.staff.grants
            and RunPerson.objects.filter(
                run_id=self.kwargs.get("run_pk"),
                run__stage_id=self.kwargs.get("pk"),
                run__stage__league=self.league,
                user=user,
                role=JUDGE,
            ).exists()
        )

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

    def _lacks_map(self, run):
        """A Line or Maze run with no map yet: there is nothing to judge it on."""
        return self.stage_type in MAP_STAGE_TYPES and run.map_id is None

    def get(self, request, *args, **kwargs):
        stage = self._get_stage()
        run = get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)
        if self._lacks_map(run):
            return render(
                request,
                "rescue/judge_no_map.html",
                self._run_context(
                    stage,
                    run,
                    can_assign_map=self.holds(Cap.SCHEDULE_EDIT),
                    stage_has_maps=stage.rescue_maps.exists(),
                ),
            )
        return render(request, self.template_name, self._context(stage, run))

    def post(self, request, *args, **kwargs):
        stage = self._get_stage()
        try:
            with transaction.atomic():
                run = lock_run_for_judging(stage, self.kwargs["run_pk"])
                if not posted_token_matches(token_for(run), request.POST, "version"):
                    return self._conflict(request, stage, run)
                blocks = [b for b in KIND.block(run) if b.blocked]
                if blocks:
                    return self._refused(
                        request, stage, run, f"Inspection: {block_message(blocks)}"
                    )
                if request.POST.get("no_show") == "1":
                    return self._save_no_show(request, stage, run)
                if self._lacks_map(run):
                    messages.error(request, "This run has no map yet, so it cannot be scored.")
                    return self._judge_redirect(stage, run)
                return self._score(request, stage, run)
        except JudgeRunLocked as locked:
            if not posted_token_matches(token_for(locked.run), request.POST, "version"):
                return self._conflict(request, stage, locked.run)
            return self._locked_response(request, stage, locked.run)

    def _refused(self, request, stage, run, reason):
        """The judge page again with ``reason`` and what the judge entered still in it, to save once
        the reason is gone. A "No show", or a run with no map to judge on, entered nothing: back to
        the page."""
        messages.error(request, reason)
        if "no_show" in request.POST or self._lacks_map(run):
            return self._judge_redirect(stage, run)
        context = {**self._context(stage, run, request.POST), "refused": True}
        return render(request, self.template_name, context, status=400)

    def _conflict(self, request, stage, run, misfit=""):
        """What the judge entered, shown as text next to the run as it is now. ``misfit``: why the log
        cannot be saved when it is not the run that changed but its map."""
        # The map itself may have changed. Keep the submitted log independent of the
        # new layout rather than placing its marks on different tiles.
        draft = request.POST
        if "no_show" in draft:
            values = {"Status": "No show"}
        elif "judge_log_json" in draft:
            values = {"Judge log": draft["judge_log_json"]}
        else:
            values = {key.title(): draft.get(key) for key in ("score", "minutes", "seconds")}
        return render(
            request,
            "rescue/_judge_base.html",
            self._run_context(stage, run, draft=values, misfit=misfit),
            status=409,
        )

    def _locked_response(self, request, stage, run):
        messages.error(request, "This run is locked and can no longer be judged.")
        return self._judge_redirect(stage, run)

    def _load_payload(self, posted):
        """The judge log of the ``posted`` data as a dict, or ``None`` if it is not a JSON object."""
        try:
            payload = json.loads(posted.get("judge_log_json") or "{}")
        except TypeError, ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    def _score_with_rules(self, request, stage, run, payload):
        """Score ``run`` with its stage's rule set and save it; a refused payload or a stage
        without rules answers the judge page with a message and what was entered."""
        try:
            fields = score_run(run, payload)
        except InvalidJudgeLog:
            return self._conflict(
                request, stage, run, misfit="Judge log was not valid for this map."
            )
        except RulesCannotScore as error:
            return self._refused(
                request, stage, run, f"The rules cannot score this run: {error.reason}"
            )
        except NoRuleSet:
            return self._refused(
                request,
                stage,
                run,
                "This stage has no scoring rules yet. Choose them on the stage page.",
            )
        return self._save_scored(request, stage, run, **fields)

    def _save_scored(self, request, stage, run, **fields):
        """Set ``fields`` on ``run``, mark it SCORED and redirect to the run list (a seated judge
        without the list: back to the run's judge screen, now locked)."""
        for name, value in fields.items():
            setattr(run, name, value)
        run.status = RescueRun.Status.SCORED
        run.save(update_fields=[*fields, "status", "updated_at"])
        messages.success(request, "Run scored.")
        return self._after_judging(stage, run)

    def _after_judging(self, stage, run):
        """Back to the run list; a seated judge without the list: the run's judge screen."""
        if not self.holds(Cap.SCHEDULE_VIEW):
            return self._judge_redirect(stage, run)
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _save_no_show(self, request, stage, run):
        """The judge's "No show": score 0, no time, the run locked like a signed one. Only a run
        not yet started (``run_writes.plan_status``, the rule of the staff paths): a run with a
        result is never wiped from this button, however stale the judge's screen."""
        refusal, _wipes = plan_status(run, RescueRun.Status.NO_SHOW)
        if refusal:
            messages.error(request, f"Not marked as a no show: {refusal}.")
            return self._judge_redirect(stage, run)
        set_no_show(run)
        messages.success(request, "Run marked as a no show.")
        return self._after_judging(stage, run)

    def _run_context(self, stage, run, **extra):
        """Template context shared by every judge page, plus ``extra``."""
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES,
            "can_no_show": plan_status(run, RescueRun.Status.NO_SHOW)[0] is None,
            # Manual edit needs the right to enter results, which a seated judge lacks.
            "can_edit_run": self.holds(Cap.RESULTS_ENTER),
            # A seated judge without the Runs page gets no Cancel link to it.
            "can_list": self.holds(Cap.SCHEDULE_VIEW),
            "judge_notes": judge_notes(run),
            **KIND.panel(run, self.staff.caps(stage.league), next_url=self.request.path),
            **extra,
        }
