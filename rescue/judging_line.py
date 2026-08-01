"""Interactive tile-by-tile judge scoring view for Rescue Line runs.

Alternative, richer entry point next to :class:`rescue.views.RescueRunEditView`'s
plain manual score form -- not a replacement. The manual form remains for
corrections/edge cases, exactly like the source CMS keeps quick admin score
edits (``routes/api/runs.js``) alongside its judge UI
(``public/javascripts/judge/line_2026.js``).

Client records raw scoring EVENTS (which tiles had which scored items,
LoP counts, victim-evacuation order, exit-bonus/showed-up flags) as the
judge taps through the tile grid; this view recomputes the authoritative
score from that raw log via :func:`rescue.judging.calculate_line_score`
(a faithful port of ``rcj-rescue-cms-1/helper/scoreCalculatorRules/2026.js``'s
``calculateLineScore``) and persists both the raw log (``RescueRun.judge_log``,
for re-scoring/audit) and the computed ``score``/``raw_score``.
"""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import View

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.forms import normalize_line_map_definition
from rescue.judging import calculate_line_score
from rescue.models import RescueRun
from rescue.views import _require_rescue_stage, _require_run_stage

#: Run statuses past which the judge UI stops accepting new scoring events.
#: New (judge-UI-specific) guard -- the plain manual edit view
#: (``RescueRunEditView``) applies no such check at all, since a host may
#: always need to correct a score by hand. The live tile-by-tile judge flow
#: is different: once a run is SIGNED off or CANCELLED there is nothing
#: left to (re)judge tile-by-tile. RUNNING/READY/PENDING/SCORED stay open
#: since re-judging (e.g. to fix a mis-tap) is legitimate right up to sign-off.
#: Mirrors the soft-reject style of ``rescue.views._map_has_locked_runs``
#: (``messages.error`` + redirect, not a 403) rather than the permission
#: gate, which stays on ``EditorRequiredMixin`` alone.
LOCKED_JUDGE_RUN_STATUSES = (RescueRun.Status.SIGNED, RescueRun.Status.CANCELLED)


def _require_line_stage(stage):
    if stage.stage_type != RESCUE_STAGE_TYPE_LINE:
        raise Http404
    return stage


def _ordered_scoring_tiles(definition, scored_items_by_key):
    """Path-ordered tile list consumable by ``calculate_line_score``.

    The map editor already computes each tile's path position into
    ``tile["index"]`` (a list; empty when the tile is disconnected from
    the start tile's path -- see ``static/js/rescue_map_editor.js``'s
    ``updateTileIndex``). Sorting on ``index[0]`` reconstructs the exact
    run-order the source CMS's client walks live and records into
    ``run.tiles[]`` (2026.js's ``run.tiles[i]`` loop index).
    """
    entries = []
    for tile_key, tile in (definition.get("tiles") or {}).items():
        index = tile.get("index") or []
        if not index:
            continue
        entries.append((index[0], tile_key, tile))
    entries.sort(key=lambda entry: entry[0])
    return [
        {
            "key": tile_key,
            "checkPoint": bool(tile.get("checkPoint")),
            "scoredItems": scored_items_by_key.get(tile_key) or [],
        }
        for _, tile_key, tile in entries
    ]


def _clean_lops(raw, length):
    cleaned = []
    for i in range(length):
        try:
            value = int(raw[i])
        except (IndexError, TypeError, ValueError):
            value = 0
        cleaned.append(max(value, 0))
    return cleaned


def _clean_rescue_order(raw):
    cleaned = []
    if not isinstance(raw, list):
        return cleaned
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        victim_type = entry.get("victimType")
        zone_type = entry.get("zoneType")
        if victim_type not in ("LIVE", "DEAD") or zone_type not in ("RED", "GREEN"):
            continue
        cleaned.append({"victimType": victim_type, "zoneType": zone_type})
    return cleaned


class RescueRunJudgeLineView(EditorRequiredMixin, _StageScopedMixin, View):
    """Tile-by-tile judge scoring for one Rescue Line run.

    Same permission/scoping as :class:`rescue.views.RescueRunEditView`
    (``EditorRequiredMixin`` + ``_StageScopedMixin``, run looked up
    scoped to the resolved stage) plus the extra ``LOCKED_JUDGE_RUN_STATUSES``
    guard documented above.
    """

    template_name = "rescue/judge_line.html"

    def _get_stage(self):
        return _require_line_stage(_require_run_stage(_require_rescue_stage(self.get_stage())))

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
        run = self._get_run(stage)

        if run.status in LOCKED_JUDGE_RUN_STATUSES:
            messages.error(request, "This run is locked and can no longer be judged.")
            return redirect("rescue:stage_run_judge_line", **self._judge_url_kwargs(stage, run))

        try:
            payload = json.loads(request.POST.get("judge_log_json") or "{}")
        except (TypeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            messages.error(request, "Judge log was not valid JSON.")
            return redirect("rescue:stage_run_judge_line", **self._judge_url_kwargs(stage, run))

        definition = normalize_line_map_definition(run.map.definition or {}, instance=run.map)
        scored_items_by_key = payload.get("tiles") if isinstance(payload.get("tiles"), dict) else {}
        ordered = _ordered_scoring_tiles(definition, scored_items_by_key)
        checkpoint_count = sum(1 for tile in ordered if tile["checkPoint"])
        evac_index = int(definition.get("EvacuationAreaLoPIndex") or 0)
        lops_length = max(checkpoint_count + 1, evac_index + 1)
        lops = _clean_lops(payload.get("LoPs"), lops_length)
        rescue_order = _clean_rescue_order(payload.get("rescueOrder"))
        exit_bonus = bool(payload.get("exitBonus"))
        showed_up = bool(payload.get("showedUp"))
        live_victim_count = int((definition.get("victims") or {}).get("live") or 0)

        result = calculate_line_score(
            lops=lops,
            tiles=[{"scoredItems": tile["scoredItems"]} for tile in ordered],
            rescue_order=rescue_order,
            evacuation_area_lop_index=evac_index,
            live_victim_count=live_victim_count,
            exit_bonus=exit_bonus,
            showed_up=showed_up,
        )

        run.judge_log = {
            "LoPs": lops,
            "tiles": scored_items_by_key,
            "rescueOrder": rescue_order,
            "exitBonus": exit_bonus,
            "showedUp": showed_up,
        }
        run.raw_score = result["raw_score"]
        run.score = result["score"]
        run.save(update_fields=["judge_log", "raw_score", "score", "updated_at"])
        messages.success(request, "Run scored.")
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _context(self, stage, run):
        definition = normalize_line_map_definition(run.map.definition or {}, instance=run.map)
        checkpoint_count = sum(
            1 for tile in (definition.get("tiles") or {}).values() if tile.get("checkPoint")
        )
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "map_definition": definition,
            "judge_log": run.judge_log or {},
            "checkpoint_count": checkpoint_count,
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES,
        }
