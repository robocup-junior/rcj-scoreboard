"""Who may open a run's judge pages and what every one of them needs first: the run, scoped to the
URL's stage, a Line or Maze stage (a Simulation run keeps its typed page), and the right to judge."""

from __future__ import annotations

from functools import cached_property

from django.http import Http404
from django.shortcuts import get_object_or_404

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.people.service import JUDGE
from core.roles import Cap
from rescue.models import MAP_STAGE_TYPES, RescueRun, RunPerson
from rescue.views.guards import _require_rescue_stage


class JudgeRunAccess(CapabilityRequiredMixin, StageScopedMixin):
    """Result staff (``Cap.RESULTS_ENTER``) and the judge seated on the run, while they hold the
    Rescue judge role (as a match's referee enters its result while an active referee)."""

    required_caps = Cap.RESULTS_ENTER

    def has_required_role(self, user, tournament) -> bool:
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

    @cached_property
    def judge_stage(self):
        stage = _require_rescue_stage(self.stage)
        if stage.stage_type not in MAP_STAGE_TYPES:
            raise Http404
        return stage

    @cached_property
    def run(self) -> RescueRun:
        return get_object_or_404(
            RescueRun.objects.select_related(
                "stage__league__tournament", "team", "field", "map", "round"
            ),
            pk=self.kwargs["run_pk"],
            stage=self.judge_stage,
        )

    @property
    def caps(self):
        return self.staff.caps(self.judge_stage.league)
