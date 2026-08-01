"""Judge-facing scoring UI for Rescue Simulation runs.

Rescue Simulation is listed as a first-class stage type
(``rescue.constants.RESCUE_STAGE_TYPE_SIMULATION``) but, as of this
module, has **no** map/run wiring anywhere else in this port:
``rescue.models.RUN_STAGE_TYPES`` (and every gate built on it --
``rescue.views._require_run_stage``, ``rescue.forms.RescueRunForm``) only
recognises Line/Maze. Extending that shared gate is out of this task's
scope (models.py/forms.py/views.py are off-limits per the CMS-port
migration plan's isolation protocol for this slice), so this module
defines its own narrow, parallel stage gate (:func:`_require_simulation_stage`)
instead of reaching into the shared one. Wiring up Simulation *map*/*run*
creation (schedule generator, map editor) is a separate, follow-on task --
this view only edits an *existing* ``RescueRun`` row, exactly like
``rescue.views.RescueRunEditView`` does for Line/Maze today.

Scoring path finding (verified by reading both files in full this
session, not assumed):

- ``rcj-rescue-cms-1/public/javascripts/judge/simulation_2026.js``
  records no tile/scoredItems event log at all -- its ``ddController``
  is a stopwatch (``toggleTime``/``tick``, lines 129-166) plus a single
  ``$scope.score`` bound directly to a number input
  (``views/judge/simulation_2026.pug:109``).
- ``rcj-rescue-cms-1/routes/api/simRuns.js``'s PUT handler (lines
  261-381) never calls ``calculateLineScore``/``calculateMazeScore`` (or
  any calculator) -- ``copyProperties`` (lines 307-331) copies whatever
  numeric ``score``/``time`` the client PUTs straight onto the Mongo
  document.

So Simulation reuses **neither** Line's nor Maze's formula, and has no
distinct formula of its own either -- it is genuinely a manual-entry
league, same in spirit as this port's existing plain ``RescueRunForm``,
just with a live stopwatch and instant clamped-score preview layered on
top (the "richer entry point" this task asks for). See
``rescue.judging.calculate_simulation_score`` for the two numeric rules
that *are* faithfully ported (score floor, clock cap).
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import View

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.judging import calculate_simulation_score
from rescue.models import RescueRun

#: Run statuses past which the judge UI (unlike the always-open manual
#: RescueRunForm edit page) refuses further scoring -- SIGNED means the
#: team has already signed off on the result, CANCELLED means the run
#: never happened. Mirrors the same soft "judge UI" guard agreed with
#: LineJudgeImpl/MazeJudgeImpl for judging_line.py/judging_maze.py
#: (RescueRunEditView itself has no such guard -- confirmed by reading
#: it; this is new judge-UI-only behaviour, not a port of an existing
#: check). RUNNING/SCORED/PENDING/READY stay editable: re-judging a run
#: that hasn't been signed off yet is legitimate.
LOCKED_JUDGE_RUN_STATUSES = (RescueRun.Status.SIGNED, RescueRun.Status.CANCELLED)


def _require_simulation_stage(stage):
    """Local equivalent of ``rescue.views._require_run_stage``, scoped to
    Simulation. See module docstring for why this can't reuse the shared
    one."""
    if stage.league_app != RESCUE_APP_LABEL or stage.stage_type != RESCUE_STAGE_TYPE_SIMULATION:
        raise Http404
    return stage


class SimulationJudgeForm(forms.Form):
    """The judge's raw entry: a point total plus elapsed minutes/seconds.

    Deliberately a plain ``forms.Form``, not a ``RescueRunForm``/
    ``ModelForm`` -- there's no tile/event structure to validate, just
    the three primitives the source CMS's judge UI collects
    (``judge/simulation_2026.pug:109,124-129``).
    """

    score = forms.IntegerField(required=True, label="Score")
    minutes = forms.IntegerField(required=False, min_value=0, initial=0, label="Minutes")
    seconds = forms.IntegerField(required=False, min_value=0, max_value=59, initial=0, label="Seconds")

    def clean_minutes(self):
        return self.cleaned_data.get("minutes") or 0

    def clean_seconds(self):
        return self.cleaned_data.get("seconds") or 0


class RescueSimulationJudgeView(EditorRequiredMixin, _StageScopedMixin, View):
    """Judge scoring page for one Rescue Simulation run.

    Same permission as the manual ``RescueRunEditView``
    (``EditorRequiredMixin`` -> ``core.scopes.can_enter_results``) plus a
    judge-UI-only locked-status guard (see ``LOCKED_JUDGE_RUN_STATUSES``).
    The plain manual score-entry form (``RescueRunForm``, once/if
    extended to Simulation) remains available for corrections regardless
    of that guard -- matching how the source CMS also keeps quick admin
    score edits alongside its judge UI (this view is the *alternative*
    richer entry point, not a replacement).
    """

    template_name = "rescue/judge_simulation.html"

    def _get_run(self, stage):
        return get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)

    def get(self, request, *args, **kwargs):
        stage = _require_simulation_stage(self.get_stage())
        run = self._get_run(stage)
        initial = self._initial_from_run(run)
        form = SimulationJudgeForm(initial=initial)
        return render(request, self.template_name, self._context(stage, run, form))

    def post(self, request, *args, **kwargs):
        stage = _require_simulation_stage(self.get_stage())
        run = self._get_run(stage)

        if run.status in LOCKED_JUDGE_RUN_STATUSES:
            messages.error(
                request,
                f"This run is {run.get_status_display()} and can no longer be judged here. "
                "Use the manual edit form for corrections.",
            )
            return redirect(
                "rescue:stage_runs",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
            )

        form = SimulationJudgeForm(request.POST)
        if form.is_valid():
            max_time_seconds = run.map.duration_seconds if run.map_id else None
            result = calculate_simulation_score(
                score=form.cleaned_data["score"],
                minutes=form.cleaned_data["minutes"],
                seconds=form.cleaned_data["seconds"],
                max_time_seconds=max_time_seconds,
            )
            run.judge_log = {
                "manual_entry": True,
                "score": form.cleaned_data["score"],
                "minutes": form.cleaned_data["minutes"],
                "seconds": form.cleaned_data["seconds"],
            }
            run.score = result["score"]
            run.raw_score = result["raw_score"]
            run.time_seconds = result["time_seconds"]
            run.status = RescueRun.Status.SCORED
            run.save(
                update_fields=["judge_log", "score", "raw_score", "time_seconds", "status", "updated_at"]
            )
            messages.success(request, "Run scored.")
            return redirect(
                "rescue:stage_runs",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
            )
        return render(request, self.template_name, self._context(stage, run, form))

    @staticmethod
    def _initial_from_run(run):
        log = run.judge_log or {}
        if log.get("manual_entry"):
            return {
                "score": log.get("score", run.score),
                "minutes": log.get("minutes", 0),
                "seconds": log.get("seconds", 0),
            }
        minutes, seconds = divmod(run.time_seconds, 60)
        return {"score": run.score, "minutes": minutes, "seconds": seconds}

    def _context(self, stage, run, form):
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "form": form,
            "max_time_seconds": run.map.duration_seconds if run.map_id else None,
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES,
        }
