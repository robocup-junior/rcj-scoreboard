"""Shared plumbing of the Rescue judge views.

:class:`JudgeRunViewBase` is the common base of
:class:`rescue.judging_line.RescueRunJudgeLineView`,
:class:`rescue.judging_maze.RescueRunJudgeMazeView` and
:class:`rescue.judging_simulation.RescueSimulationJudgeView`.
"""

from __future__ import annotations

import json

from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext, pgettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from core.concurrency import posted_token_matches, token_for
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.people.seats import JUDGE
from core.roles import Cap
from inspection.rules import block_message
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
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
    implement ``_score`` and ``_context``.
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
                    messages.error(
                        request,
                        gettext("Inspection: %(message)s") % {"message": block_message(blocks)},
                    )
                    return self._judge_redirect(stage, run)
                if request.POST.get("no_show") == "1":
                    return self._save_no_show(request, stage, run)
                if self._lacks_map(run):
                    messages.error(
                        request, gettext("This run has no map yet, so it cannot be scored.")
                    )
                    return self._judge_redirect(stage, run)
                return self._score(request, stage, run)
        except JudgeRunLocked as locked:
            if not posted_token_matches(token_for(locked.run), request.POST, "version"):
                return self._conflict(request, stage, locked.run)
            return self._locked_response(request, stage, locked.run)

    def _conflict(self, request, stage, run):
        # The map itself may have changed. Keep the submitted log independent of the
        # new layout rather than placing its marks on different tiles.
        draft = request.POST
        if "no_show" in draft:
            values = {gettext("Status"): pgettext("run", "No show")}
        elif "judge_log_json" in draft:
            values = {gettext("Judge log"): draft["judge_log_json"]}
        else:
            values = {
                field.label: draft.get(key)
                for key, field in SimulationJudgeForm.base_fields.items()
            }
        return render(
            request,
            "rescue/_judge_base.html",
            self._run_context(stage, run, draft=values),
            status=409,
        )

    def _locked_response(self, request, stage, run):
        messages.error(request, gettext("This run is locked and can no longer be judged."))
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
            messages.error(request, gettext("Judge log was not valid for this map."))
            return self._judge_redirect(stage, run)
        except RulesCannotScore as error:
            messages.error(
                request,
                gettext("The rules cannot score this run: %(reason)s") % {"reason": error.reason},
            )
            return self._judge_redirect(stage, run)
        except NoRuleSet:
            messages.error(
                request,
                gettext("This stage has no scoring rules yet. Choose them on the stage page."),
            )
            return self._judge_redirect(stage, run)
        return self._save_scored(request, stage, run, **fields)

    def _save_scored(self, request, stage, run, **fields):
        """Set ``fields`` on ``run``, mark it SCORED and redirect to the run list (a seated judge
        without the list: back to the run's judge screen, now locked)."""
        for name, value in fields.items():
            setattr(run, name, value)
        run.status = RescueRun.Status.SCORED
        run.save(update_fields=[*fields, "status", "updated_at"])
        messages.success(request, gettext("Run scored."))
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
            messages.error(
                request, gettext("Not marked as a no show: %(reason)s.") % {"reason": refusal}
            )
            return self._judge_redirect(stage, run)
        set_no_show(run)
        messages.success(request, gettext("Run marked as a no show."))
        return self._after_judging(stage, run)

    def _score(self, request, stage, run):
        """Score ``run`` (row-locked by the caller) from the posted JSON judge log."""
        payload = self._load_payload(request)
        if payload is None:
            messages.error(request, gettext("Judge log was not valid JSON."))
            return self._judge_redirect(stage, run)
        return self._score_with_rules(request, stage, run, payload)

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


class RescueRunJudgeLineView(JudgeRunViewBase):
    """Tile-by-tile judge scoring for one Rescue Line run."""

    template_name = "rescue/judge_line.html"
    stage_type = RESCUE_STAGE_TYPE_LINE
    judge_url_name = "rescue:stage_run_judge_line"

    def _context(self, stage, run):
        from rescue.maps import model as map_model
        from rescue.rules.adapters.line import build_line_path_tiles, checkpoint_count
        from rescue.rules.service import wanted_variant

        doc = map_model.load(run.map)
        path = build_line_path_tiles(doc, entry_rules=wanted_variant(stage) == "entry")
        victims = map_model.victim_counts(doc)
        return self._run_context(
            stage,
            run,
            path_tiles=path,
            judge_log=run.judge_log or {},
            checkpoint_count=checkpoint_count(path),
            max_live_victims=victims["live"],
            max_dead_victims=victims["dead"],
            victim_choices=[
                ("LIVE", pgettext("victim", "Live")),
                ("DEAD", pgettext("victim", "Dead")),
            ],
            zone_choices=[("GREEN", gettext("Green zone")), ("RED", gettext("Red zone"))],
        )


class RescueRunJudgeMazeView(JudgeRunViewBase):
    """Tile-by-tile judge scoring for one Rescue Maze run."""

    template_name = "rescue/judge_maze.html"
    stage_type = RESCUE_STAGE_TYPE_MAZE
    judge_url_name = "rescue:stage_run_judge_maze"

    def _context(self, stage, run):
        from rescue.maps.legacy_editor import editor_definition
        from rescue.rules.adapters.maze import ordered_scoring_tiles

        definition = editor_definition(run.map)
        ordered_cells = ordered_scoring_tiles(definition)
        return self._run_context(
            stage,
            run,
            map_definition=definition,
            ordered_tile_keys=[key for key, _tile in ordered_cells],
            judge_log=run.judge_log or {},
        )


class SimulationJudgeForm(forms.Form):
    """Raw entry for a Rescue Simulation run: score plus elapsed minutes/seconds."""

    score = forms.IntegerField(required=True, label=_("Score"))
    minutes = forms.IntegerField(
        required=False, min_value=0, initial=0, label=pgettext_lazy("field label", "Minutes")
    )
    seconds = forms.IntegerField(
        required=False,
        min_value=0,
        max_value=59,
        initial=0,
        label=pgettext_lazy("field label", "Seconds"),
    )

    def clean_minutes(self):
        return self.cleaned_data.get("minutes") or 0

    def clean_seconds(self):
        return self.cleaned_data.get("seconds") or 0


class RescueSimulationJudgeView(JudgeRunViewBase):
    """Judge scoring page for one Rescue Simulation run."""

    template_name = "rescue/judge_simulation.html"
    stage_type = RESCUE_STAGE_TYPE_SIMULATION
    judge_url_name = "rescue:stage_run_judge_simulation"

    def _locked_response(self, request, stage, run):
        messages.error(request, gettext("This run is locked and can no longer be judged."))
        return self._after_judging(stage, run)

    def _score(self, request, stage, run):
        form = SimulationJudgeForm(request.POST)
        if form.is_valid():
            return self._score_with_rules(request, stage, run, form.cleaned_data)
        return render(request, self.template_name, self._context(stage, run, form), status=400)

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

    def _context(self, stage, run, form=None):
        from rescue.rules.adapters.simulation import limits
        from rescue.rules.service import NoRuleSet, rule_set_for

        if form is None:
            form = SimulationJudgeForm(initial=self._initial_from_run(run))
        try:
            bounds = limits(rule_set_for(stage).definition)
        except NoRuleSet:
            bounds = limits({"nodes": []})
        return self._run_context(
            stage,
            run,
            form=form,
            max_time_seconds=bounds["max_time_seconds"],
            min_score=bounds["min_score"],
            max_score=bounds["max_score"],
        )
