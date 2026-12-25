"""The judge screen of a Rescue Simulation run: a typed score and the time from a stopwatch.

A Simulation run has no map and no events to tap. Its rule set holds the limits of the score and the
clock.
"""

from django import forms
from django.shortcuts import render

from rescue.constants import RESCUE_STAGE_TYPE_SIMULATION
from rescue.judge.views import JudgeRunViewBase
from rescue.rules.adapters.simulation import limits
from rescue.rules.service import NoRuleSet, rule_set_for


class SimulationJudgeForm(forms.Form):
    score = forms.IntegerField(required=True, label="Score")
    minutes = forms.IntegerField(required=False, min_value=0, initial=0, label="Minutes")
    seconds = forms.IntegerField(
        required=False, min_value=0, max_value=59, initial=0, label="Seconds"
    )

    def clean_minutes(self):
        return self.cleaned_data.get("minutes") or 0

    def clean_seconds(self):
        return self.cleaned_data.get("seconds") or 0


class RescueSimulationJudgeView(JudgeRunViewBase):
    template_name = "rescue/judge_simulation.html"
    stage_types = frozenset({RESCUE_STAGE_TYPE_SIMULATION})

    def _locked_response(self):
        return self._after_judging()  # staff back to the Runs page

    def _score(self):
        form = SimulationJudgeForm(self.request.POST)
        if form.is_valid():
            return self._score_with_rules(form.cleaned_data)
        context = self._context(self.request.POST)
        return render(self.request, self.template_name, context, status=400)

    def _initial_from_run(self):
        run = self.run
        log = run.judge_log or {}
        if log.get("manual_entry"):
            return {
                "score": log.get("score", run.score),
                "minutes": log.get("minutes", 0),
                "seconds": log.get("seconds", 0),
            }
        minutes, seconds = divmod(run.time_seconds, 60)
        return {"score": run.score, "minutes": minutes, "seconds": seconds}

    def _context(self, posted=None):
        form = SimulationJudgeForm(posted, initial=self._initial_from_run())
        try:
            bounds = limits(rule_set_for(self.stage).definition)
        except NoRuleSet:
            bounds = limits({"nodes": []})
        return self._run_context(
            form=form,
            max_time_seconds=bounds["max_time_seconds"],
            min_score=bounds["min_score"],
            max_score=bounds["max_score"],
        )
