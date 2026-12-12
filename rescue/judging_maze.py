"""Interactive tile-by-tile judge scoring view for Rescue Maze runs.

Alternative, richer entry point next to :class:`rescue.views.runs.RescueRunEditView`'s
plain manual score form -- not a replacement, exactly like
:class:`rescue.judging_line.RescueRunJudgeLineView` for Rescue Line (see
that module's docstring for the shared design rationale).

Client records raw scoring EVENTS (static tile flags merged with judge
taps -- scored checkpoints/speedbumps/ramps/steps, blue-tile visit
counts, per-edge victim rescues + rescue-kit counts, plus a per-run LoP
count, exit-bonus flag, and misidentification count) as the judge works
through the maze grid; this view recomputes the authoritative score from
that raw log with the stage's rule set (:mod:`rescue.rules`) and persists
the raw log (``RescueRun.judge_log``, for re-scoring/audit), the breakdown,
the rule version and the computed ``score``/``raw_score``.
"""

from __future__ import annotations

from django.contrib import messages

from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.forms import normalize_maze_map_definition
from rescue.judging_views import JudgeRunViewBase
from rescue.rules.adapters.maze import ordered_scoring_tiles


class RescueRunJudgeMazeView(JudgeRunViewBase):
    """Tile-by-tile judge scoring for one Rescue Maze run."""

    template_name = "rescue/judge_maze.html"
    stage_type = RESCUE_STAGE_TYPE_MAZE
    judge_url_name = "rescue:stage_run_judge_maze"

    def _score(self, request, stage, run):
        """Score ``run`` (row-locked by the caller) from the posted judge log."""
        payload = self._load_payload(request)
        if payload is None:
            messages.error(request, "Judge log was not valid JSON.")
            return self._judge_redirect(stage, run)
        return self._score_with_rules(request, stage, run, payload)

    def _context(self, stage, run):
        definition = normalize_maze_map_definition(run.map.definition or {}, instance=run.map)
        ordered_cells = ordered_scoring_tiles(definition)
        saved_log = run.judge_log or {}
        return self._run_context(
            stage,
            run,
            map_definition=definition,
            ordered_tile_keys=[key for key, _tile in ordered_cells],
            judge_log=saved_log,
        )
