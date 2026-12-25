"""The judge screens of a run: the rules every league shares, and the Line and Maze pages, whose
script posts a log of what the judge tapped on the map (Simulation: :mod:`rescue.judge.simulation`).

A judge screen only collects what was entered. ``rules.service.score_run`` works the score out from
it, and the entry is stored with the run (``RescueRun.judge_log``) to re-score it later. Corrections
past sign-off are made on the run's edit form.
"""

import json

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import View

from core.concurrency import posted_token_matches, token_for
from core.mixins import CapabilityRequiredMixin
from core.people.service import JUDGE
from core.roles import Cap
from inspection.rules import block_message
from inspection.team_notes import confirmed_notes
from rescue.constants import RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.inspection_gate import KIND
from rescue.maps import model as map_model
from rescue.maps.legacy_editor import editor_definition
from rescue.models import MAP_STAGE_TYPES, RescueRun, RunPerson
from rescue.rules.adapters.line import build_line_path_tiles, checkpoint_count
from rescue.rules.service import NoRuleSet, RulesCannotScore, score_run, wanted_variant
from rescue.run_writes import (
    LOCKED_JUDGE_RUN_STATUSES,
    InvalidJudgeLog,
    lock_run,
    plan_status,
    set_no_show,
)
from rescue.views.base import RescueStagePage


class JudgeRunViewBase(CapabilityRequiredMixin, RescueStagePage, View):
    """Show a run's judge screen and save what the judge entered, checked under the run's row lock.

    Open to result staff (``Cap.RESULTS_ENTER``) and the judge seated on the run. A league's page sets
    ``stage_types`` and ``template_name`` and writes ``_context``; one that posts no judge log also
    writes ``_score``. ``self.run`` is the run, row-locked in a POST.
    """

    required_caps = Cap.RESULTS_ENTER

    def has_required_role(self) -> bool:
        """Result staff, or the judge seated on this run while they still hold the Rescue judge
        role (as a match's referee enters its result while an active referee,
        ``soccer.permissions.can_edit_match``)."""
        # Filtered by the URL's ids, not ``self.stage``: a stage of another league answers the
        # gate's 403 first, as for anyone without the right.
        return super().has_required_role() or (
            JUDGE in self.staff.grants
            and RunPerson.objects.filter(
                run_id=self.kwargs.get("run_pk"),
                run__stage_id=self.kwargs.get("pk"),
                run__stage__league=self.league,
                user=self.request.user,
                role=JUDGE,
            ).exists()
        )

    def _context(self, posted=None) -> dict:
        """The page's context; ``posted``: a refused save's POST data, shown in place of the stored
        log."""
        raise NotImplementedError

    def _judge_redirect(self):
        return redirect(self.url(self.request.resolver_match.view_name, run_pk=self.run.pk))

    def _lacks_map(self):
        """A Line or Maze run with no map yet: there is nothing to judge it on."""
        return self.stage.stage_type in MAP_STAGE_TYPES and self.run.map_id is None

    def get(self, request, *args, **kwargs):
        self.run = get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=self.stage)
        if self._lacks_map():
            context = self._run_context(
                can_assign_map=self.holds(Cap.SCHEDULE_EDIT),
                stage_has_maps=self.stage.rescue_maps.exists(),
            )
            return render(request, "rescue/judge_no_map.html", context)
        return render(request, self.template_name, self._context())

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.run = lock_run(self.stage, self.kwargs["run_pk"])
        if not posted_token_matches(token_for(self.run), request.POST, "version"):
            return self._conflict()
        if self.run.status in LOCKED_JUDGE_RUN_STATUSES:
            messages.error(request, "This run is locked and can no longer be judged.")
            return self._locked_response()
        blocks = [b for b in KIND.block(self.run) if b.blocked]
        if blocks:
            return self._refused(f"Inspection: {block_message(blocks)}")
        if request.POST.get("no_show") == "1":
            return self._save_no_show()
        if self._lacks_map():
            messages.error(request, "This run has no map yet, so it cannot be scored.")
            return self._judge_redirect()
        return self._score()

    def _refused(self, reason):
        """The judge page again with ``reason`` and what the judge entered still in it, to save once
        the reason is gone. A "No show", or a run with no map to judge on, entered nothing: back to
        the page."""
        messages.error(self.request, reason)
        if "no_show" in self.request.POST or self._lacks_map():
            return self._judge_redirect()
        context = {**self._context(self.request.POST), "refused": True}
        return render(self.request, self.template_name, context, status=400)

    def _conflict(self, misfit=""):
        """What the judge entered, shown as text next to the run as it is now. ``misfit``: why the log
        cannot be saved when it is not the run that changed but its map."""
        # The map itself may have changed. Keep the submitted log independent of the
        # new layout rather than placing its marks on different tiles.
        draft = self.request.POST
        if "no_show" in draft:
            values = {"Status": "No show"}
        elif "judge_log_json" in draft:
            values = {"Judge log": draft["judge_log_json"]}
        else:
            values = {key.title(): draft.get(key) for key in ("score", "minutes", "seconds")}
        return render(
            self.request,
            "rescue/_judge_base.html",
            self._run_context(draft=values, misfit=misfit),
            status=409,
        )

    def _locked_response(self):
        """Where a save of a run that can no longer be judged goes."""
        return self._judge_redirect()

    def _posted_log(self, posted) -> dict | None:
        """The judge log of the ``posted`` data, or ``None`` if it is not a JSON object."""
        try:
            log = json.loads(posted.get("judge_log_json") or "{}")
        except TypeError, ValueError:
            return None
        return log if isinstance(log, dict) else None

    def _shown_log(self, posted) -> dict:
        return (self.run.judge_log if posted is None else self._posted_log(posted)) or {}

    def _score(self):
        """Score the run from what was posted."""
        log = self._posted_log(self.request.POST)
        if log is None:
            messages.error(self.request, "Judge log was not valid JSON.")
            return self._judge_redirect()
        return self._score_with_rules(log)

    def _score_with_rules(self, payload):
        """Score the run with its stage's rule set and save it; a refused payload or a stage
        without rules answers the judge page with a message and what was entered. Then back to the run
        list (:meth:`_after_judging`)."""
        try:
            fields = score_run(self.run, payload)
        except InvalidJudgeLog:
            return self._conflict(misfit="Judge log was not valid for this map.")
        except RulesCannotScore as error:
            return self._refused(f"The rules cannot score this run: {error.reason}")
        except NoRuleSet:
            return self._refused(
                "This stage has no scoring rules yet. Choose them on the stage page.",
            )
        for name, value in fields.items():
            setattr(self.run, name, value)
        self.run.status = RescueRun.Status.SCORED
        self.run.save(update_fields=[*fields, "status", "updated_at"])
        messages.success(self.request, "Run scored.")
        return self._after_judging()

    def _after_judging(self):
        """Back to the run list; a seated judge without the list: the run's judge screen."""
        if not self.holds(Cap.SCHEDULE_VIEW):
            return self._judge_redirect()
        return redirect(self.url("rescue:stage_runs"))

    def _save_no_show(self):
        """The judge's "No show": score 0, no time, the run locked like a signed one. Only a run
        not yet started (``run_writes.plan_status``, the rule of the staff paths): a run with a
        result is never wiped from this button, however stale the judge's screen."""
        refusal, _wipes = plan_status(self.run, RescueRun.Status.NO_SHOW)
        if refusal:
            messages.error(self.request, f"Not marked as a no show: {refusal}.")
            return self._judge_redirect()
        set_no_show(self.run)
        messages.success(self.request, "Run marked as a no show.")
        return self._after_judging()

    def _run_context(self, **extra):
        """Template context shared by every judge page, plus ``extra``."""
        return self.page_context(
            run=self.run,
            locked=self.run.status in LOCKED_JUDGE_RUN_STATUSES,
            can_no_show=plan_status(self.run, RescueRun.Status.NO_SHOW)[0] is None,
            # Manual edit needs the right to enter results, which a seated judge lacks.
            can_edit_run=self.holds(Cap.RESULTS_ENTER),
            # A seated judge without the Runs page gets no Cancel link to it.
            can_list=self.holds(Cap.SCHEDULE_VIEW),
            judge_notes=confirmed_notes(KIND, self.run),
            **KIND.panel(self.run, self.staff.caps(self.league), next_url=self.request.path),
            **extra,
        )


class RescueRunJudgeLineView(JudgeRunViewBase):
    """The route of a Line map tile by tile, with the lack of progress counts, the victims and the
    exit bonus."""

    template_name = "rescue/judge_line.html"
    stage_types = frozenset({RESCUE_STAGE_TYPE_LINE})

    def _context(self, posted=None):
        doc = map_model.load(self.run.map)
        path = build_line_path_tiles(doc, entry_rules=wanted_variant(self.stage) == "entry")
        victims = map_model.victim_counts(doc)
        return self._run_context(
            path_tiles=path,
            judge_log=self._shown_log(posted),
            checkpoint_count=checkpoint_count(path),
            max_live_victims=victims["live"],
            max_dead_victims=victims["dead"],
            victim_choices=[("LIVE", "Live"), ("DEAD", "Dead")],
            zone_choices=[("GREEN", "Green zone"), ("RED", "Red zone")],
        )


class RescueRunJudgeMazeView(JudgeRunViewBase):
    """The grid of a Maze map with its scoring tiles, victims and rescue kits, and the run's lack of
    progress, exit bonus and misidentification counts."""

    template_name = "rescue/judge_maze.html"
    stage_types = frozenset({RESCUE_STAGE_TYPE_MAZE})

    def _context(self, posted=None):
        return self._run_context(
            map_definition=editor_definition(self.run.map),
            judge_log=self._shown_log(posted),
        )
