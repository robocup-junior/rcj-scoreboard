"""Interactive tile-by-tile judge scoring view for Rescue Maze runs.

Alternative, richer entry point next to :class:`rescue.views.RescueRunEditView`'s
plain manual score form -- not a replacement, exactly like
:class:`rescue.judging_line.RescueRunJudgeLineView` for Rescue Line (see
that module's docstring for the shared design rationale).

Client records raw scoring EVENTS (static tile flags merged with judge
taps -- scored checkpoints/speedbumps/ramps/steps, blue-tile visit
counts, per-edge victim rescues + rescue-kit counts, plus a per-run LoP
count, exit-bonus flag, and misidentification count) as the judge works
through the maze grid; this view recomputes the authoritative score from
that raw log via :func:`rescue.judging.calculate_maze_score` (a faithful
port of ``rcj-rescue-cms-1/helper/scoreCalculatorRules/2026.js``'s
``calculateMazeScore``) and persists both the raw log
(``RescueRun.judge_log``, for re-scoring/audit) and the computed
``score``/``raw_score``.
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
from rescue.constants import RESCUE_MAZE_VICTIM_EDGES, RESCUE_STAGE_TYPE_MAZE
from rescue.forms import normalize_maze_map_definition
from rescue.judging import calculate_maze_score
from rescue.models import RescueRun
from rescue.run_writes import (
    LOCKED_JUDGE_RUN_STATUSES,
    InvalidJudgeLog,
    JudgeRunLocked,
    lock_run_for_judging,
)
from rescue.views import _require_rescue_stage, _require_run_stage


def _require_maze_stage(stage):
    if stage.stage_type != RESCUE_STAGE_TYPE_MAZE:
        raise Http404
    return stage


def _ordered_scoring_tiles(definition):
    """Every tile cell (``isTile: True``), sorted by cell key for a stable,
    deterministic iteration order.

    Unlike Line, Maze's ``calculate_maze_score`` has no path-distance-
    dependent scoring (no checkpoint-segment tile-count term) -- tile
    order only needs to be *stable* (it feeds ``kits_by_victim``'s
    ``f"{tile_index}:{edge}"`` identity key), not a physically walked
    path. Sorting by cell key is simpler and sufficient.
    """
    cells = definition.get("cells") or {}
    entries = [
        (key, cell["tile"])
        for key, cell in cells.items()
        if cell.get("isTile") and isinstance(cell.get("tile"), dict)
    ]
    entries.sort(key=lambda entry: entry[0])
    return entries


def _count(value):
    """Non-negative int from a judge-entered count; anything non-numeric is 0."""
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _build_tiles_payload(ordered_cells, judge_events_by_key):
    """Merge each tile's static map attributes with the judge's recorded
    events for that tile into the dict shape ``calculate_maze_score``
    expects (see its docstring).

    Raises :class:`InvalidJudgeLog` when a tile's events are not an object.
    """
    tiles = []
    for tile_key, tile in ordered_cells:
        events = judge_events_by_key.get(tile_key)
        if events is None:
            events = {}
        elif not isinstance(events, dict):
            raise InvalidJudgeLog
        victims = tile.get("victims") or {}
        cognitive_targets = tile.get("cognitiveTargets") or {}
        cognitive_rings = {
            edge: (cognitive_targets.get(edge) or {}).get("rings")
            for edge in RESCUE_MAZE_VICTIM_EDGES
        }
        scored_victims = _as_dict(events.get("scored_victims"))
        rescue_kits = _as_dict(events.get("rescue_kits"))
        tiles.append(
            {
                "is_linear": bool(events.get("is_linear")),
                "checkpoint": bool(tile.get("checkpoint")),
                "speedbump": bool(tile.get("speedbump")),
                "ramp": bool(tile.get("ramp")),
                "steps": bool(tile.get("steps")),
                "blue": bool(tile.get("blue")),
                "scored_checkpoint": bool(events.get("scored_checkpoint")),
                "scored_speedbump": bool(events.get("scored_speedbump")),
                "scored_ramp": bool(events.get("scored_ramp")),
                "scored_steps": bool(events.get("scored_steps")),
                "blue_visits": _count(events.get("blue_visits")),
                "victims": victims,
                "cognitive_rings": cognitive_rings,
                "scored_victims": {
                    edge: bool(scored_victims.get(edge)) for edge in RESCUE_MAZE_VICTIM_EDGES
                },
                "rescue_kits": {
                    edge: _count(rescue_kits.get(edge)) for edge in RESCUE_MAZE_VICTIM_EDGES
                },
            }
        )
    return tiles


class RescueRunJudgeMazeView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Tile-by-tile judge scoring for one Rescue Maze run.

    Same permission/scoping as :class:`rescue.judging_line.RescueRunJudgeLineView`.
    """

    required_caps = Cap.RESULTS_ENTER

    template_name = "rescue/judge_maze.html"

    def _get_stage(self):
        return _require_maze_stage(_require_run_stage(_require_rescue_stage(self.stage)))

    def _get_run(self, stage):
        return get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)

    def _judge_url_kwargs(self, stage, run):
        return {
            "slug": self.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        }

    def get(self, request, *args, **kwargs):
        stage = self._get_stage()
        run = self._get_run(stage)
        return render(request, self.template_name, self._context(stage, run))

    def post(self, request, *args, **kwargs):
        stage = self._get_stage()
        try:
            with transaction.atomic():
                run = lock_run_for_judging(stage, self.kwargs["run_pk"])
                return self._score(request, stage, run)
        except JudgeRunLocked as locked:
            messages.error(request, "This run is locked and can no longer be judged.")
            return redirect(
                "rescue:stage_run_judge_maze", **self._judge_url_kwargs(stage, locked.run)
            )

    def _score(self, request, stage, run):
        """Score ``run`` (row-locked by the caller) from the posted judge log."""
        try:
            payload = json.loads(request.POST.get("judge_log_json") or "{}")
        except TypeError, ValueError:
            payload = None
        if not isinstance(payload, dict):
            messages.error(request, "Judge log was not valid JSON.")
            return redirect("rescue:stage_run_judge_maze", **self._judge_url_kwargs(stage, run))

        definition = normalize_maze_map_definition(run.map.definition or {}, instance=run.map)
        ordered_cells = _ordered_scoring_tiles(definition)
        judge_events_by_key = payload.get("tiles") if isinstance(payload.get("tiles"), dict) else {}
        try:
            tiles = _build_tiles_payload(ordered_cells, judge_events_by_key)
        except InvalidJudgeLog:
            messages.error(request, "Judge log was not valid for this map.")
            return redirect("rescue:stage_run_judge_maze", **self._judge_url_kwargs(stage, run))

        lops = _count(payload.get("LoPs"))
        misidentification = _count(payload.get("misidentification"))
        exit_bonus = bool(payload.get("exitBonus"))

        result = calculate_maze_score(
            lops=lops,
            tiles=tiles,
            exit_bonus=exit_bonus,
            misidentification=misidentification,
        )

        run.judge_log = {
            "LoPs": lops,
            "tiles": judge_events_by_key,
            "exitBonus": exit_bonus,
            "misidentification": misidentification,
        }
        run.raw_score = result["score"]
        run.score = result["score"]
        run.status = RescueRun.Status.SCORED
        run.save(update_fields=["judge_log", "raw_score", "score", "status", "updated_at"])
        messages.success(request, "Run scored.")
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _context(self, stage, run):
        definition = normalize_maze_map_definition(run.map.definition or {}, instance=run.map)
        ordered_cells = _ordered_scoring_tiles(definition)
        saved_log = run.judge_log or {}
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "map_definition": definition,
            "ordered_tile_keys": [key for key, _tile in ordered_cells],
            "judge_log": saved_log,
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES,
        }
