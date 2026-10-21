"""Interactive tile-by-tile judge scoring view for Rescue Line runs.

Alternative, richer entry point next to :class:`rescue.views.RescueRunEditView`'s
plain manual score form -- not a replacement. The manual form remains for
corrections/edge cases, exactly like the source CMS keeps quick admin score
edits (``routes/api/runs.js``) alongside its judge UI
(``public/javascripts/judge/line_2026.js``).

Client records which map items were scored at each path position, plus
LoP counts, victim-evacuation order and exit-bonus/showed-up flags, as the
judge taps through the tile grid. This view rebuilds the full scorable
item list from the stored map (see :func:`build_line_path_tiles`), takes
only a scored flag per item from the browser, recomputes the
authoritative score via :func:`rescue.judging.calculate_line_score`
(a faithful port of ``rcj-rescue-cms-1/helper/scoreCalculatorRules/2026.js``'s
``calculateLineScore``) and persists both the cleaned log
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

from core.mixins import EditorRequiredMixin, StageScopedMixin
from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.forms import normalize_line_map_definition
from rescue.judging import calculate_line_score
from rescue.models import RescueLeagueConfig, RescueRun
from rescue.run_writes import (
    LOCKED_JUDGE_RUN_STATUSES,
    InvalidJudgeLog,
    JudgeRunLocked,
    lock_run_for_judging,
)
from rescue.views import _require_rescue_stage


def _tile_path_indices(tile):
    return [
        index
        for index in (tile.get("index") or [])
        if isinstance(index, int) and not isinstance(index, bool) and index >= 0
    ]


def _map_count(value):
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0


def _tile_scorable_items(tile):
    """Scorable items of one map tile, in ``initRunData.js``'s push order
    (obstacle, speedbump, gap, intersection, seesaw, ramp, checkpoint)."""
    tile_type = tile.get("tileType") or {}
    tile_items = tile.get("items") or {}
    counts = (
        ("obstacle", _map_count(tile_items.get("obstacles"))),
        ("speedbump", _map_count(tile_items.get("speedbumps"))),
        ("gap", _map_count(tile_type.get("gaps"))),
        ("intersection", _map_count(tile_type.get("intersections"))),
        ("seesaw", _map_count(tile_type.get("seesaw"))),
        ("ramp", 1 if tile_items.get("rampPoints") else 0),
        ("checkpoint", 1 if tile.get("checkPoint") else 0),
    )
    return [{"item": item, "count": count} for item, count in counts if count > 0]


def build_line_path_tiles(definition, *, entry_rules=False):
    """One entry per path index, every scorable map item listed.

    Port of ``rcj-rescue-cms-1/helper/initRunData.js`` ``initLine``: a
    tile the path crosses several times (``tile["index"]`` holds every
    visit, see ``static/js/rescue_map_editor.js``'s ``updateTileIndex``)
    gets one run position per visit, and every map item -- including
    checkpoints the robot never reaches -- is listed so checkpoint
    distances and the LoP segment index advance exactly as in the source.
    The path length is derived from the highest tile index (the editor's
    ``indexCount`` is the same value on a consistent map). With
    ``entry_rules`` (source rules ``2025E``/``2026E``, i.e. Line Entry),
    consecutive ramp positions collapse into one scorable ramp.
    """
    tiles = definition.get("tiles") or {}
    length = 0
    for tile in tiles.values():
        for index in _tile_path_indices(tile):
            length = max(length, index + 1)
    path = [{"index": i, "key": None, "items": []} for i in range(length)]
    for tile_key, tile in tiles.items():
        items = _tile_scorable_items(tile)
        for index in _tile_path_indices(tile):
            path[index]["key"] = tile_key
            path[index]["items"].extend(dict(item) for item in items)

    if entry_rules:
        ramp_continues = False
        for entry in reversed(path):
            ramp = next((item for item in entry["items"] if item["item"] == "ramp"), None)
            if ramp is None:
                ramp_continues = False
            elif ramp_continues:
                entry["items"].remove(ramp)
            else:
                ramp_continues = True
    return path


def _clean_scored_tiles(raw, path):
    """Validate the browser's ``{path index: [scored item names]}`` map.

    Raises :class:`InvalidJudgeLog` for anything the stock UI never
    sends: a non-object, an unknown path index, a non-list value, or an
    item name not present at that path position.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InvalidJudgeLog
    cleaned = {}
    for raw_index, names in raw.items():
        try:
            index = int(raw_index)
        except TypeError, ValueError:
            raise InvalidJudgeLog from None
        if str(index) != str(raw_index) or not 0 <= index < len(path):
            raise InvalidJudgeLog
        if not isinstance(names, list):
            raise InvalidJudgeLog
        available = {item["item"] for item in path[index]["items"]}
        if any(not isinstance(name, str) or name not in available for name in names):
            raise InvalidJudgeLog
        if names:
            cleaned[str(index)] = sorted(set(names))
    return cleaned


def _scoring_tiles(path, scored_by_index):
    return [
        {
            "scoredItems": [
                {
                    "item": item["item"],
                    "scored": int(item["item"] in scored_by_index.get(str(entry["index"]), ())),
                    "count": item["count"],
                }
                for item in entry["items"]
            ]
        }
        for entry in path
    ]


def _checkpoint_count(path):
    return sum(1 for entry in path for item in entry["items"] if item["item"] == "checkpoint")


def _is_line_entry(league):
    return RescueLeagueConfig.objects.filter(
        league=league, subleague=RescueLeagueConfig.Subleague.LINE_ENTRY
    ).exists()


def _clean_lops(raw, length):
    cleaned = []
    for i in range(length):
        try:
            value = int(raw[i])
        except IndexError, KeyError, TypeError, ValueError, OverflowError:
            value = 0
        cleaned.append(max(value, 0))
    return cleaned


def _clean_rescue_order(raw, *, max_live, max_dead):
    """Valid evacuation entries, capped per victim type at the map's
    live/dead counts (source UI cap: ``line_2026.js`` ``addVictim``)."""
    cleaned = []
    if not isinstance(raw, list):
        return cleaned
    remaining = {"LIVE": max_live, "DEAD": max_dead}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        victim_type = entry.get("victimType")
        zone_type = entry.get("zoneType")
        if victim_type not in ("LIVE", "DEAD") or zone_type not in ("RED", "GREEN"):
            continue
        if remaining[victim_type] <= 0:
            continue
        remaining[victim_type] -= 1
        cleaned.append({"victimType": victim_type, "zoneType": zone_type})
    return cleaned


class JudgeRunViewBase(EditorRequiredMixin, StageScopedMixin, View):
    """Shared GET/POST plumbing of the Line, Maze and Simulation judge views.

    Same permission/scoping as :class:`rescue.views.RescueRunEditView`
    (``EditorRequiredMixin`` + ``StageScopedMixin``, run looked up
    scoped to the resolved stage) plus the ``LOCKED_JUDGE_RUN_STATUSES``
    guard of :mod:`rescue.run_writes`, checked under a row lock on POST.
    Subclasses set ``template_name``/``stage_type``/``judge_url_name`` and
    implement ``_score`` and ``_context``.
    """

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


class RescueRunJudgeLineView(JudgeRunViewBase):
    """Tile-by-tile judge scoring for one Rescue Line run."""

    template_name = "rescue/judge_line.html"
    stage_type = RESCUE_STAGE_TYPE_LINE
    judge_url_name = "rescue:stage_run_judge_line"

    def _score(self, request, stage, run):
        """Score ``run`` (row-locked by the caller) from the posted judge log."""
        payload = self._load_payload(request)
        if payload is None:
            messages.error(request, "Judge log was not valid JSON.")
            return self._judge_redirect(stage, run)

        definition = normalize_line_map_definition(run.map.definition or {}, instance=run.map)
        path = build_line_path_tiles(definition, entry_rules=_is_line_entry(stage.league))
        try:
            scored_by_index = _clean_scored_tiles(payload.get("tiles"), path)
        except InvalidJudgeLog:
            messages.error(request, "Judge log was not valid for this map.")
            return self._judge_redirect(stage, run)
        checkpoint_count = _checkpoint_count(path)
        evac_index = int(definition.get("EvacuationAreaLoPIndex") or 0)
        lops_length = max(checkpoint_count + 1, evac_index + 1)
        lops = _clean_lops(payload.get("LoPs"), lops_length)
        victims = definition.get("victims") or {}
        live_victim_count = int(victims.get("live") or 0)
        rescue_order = _clean_rescue_order(
            payload.get("rescueOrder"),
            max_live=live_victim_count,
            max_dead=int(victims.get("dead") or 0),
        )
        exit_bonus = bool(payload.get("exitBonus"))
        showed_up = bool(payload.get("showedUp"))

        result = calculate_line_score(
            lops=lops,
            tiles=_scoring_tiles(path, scored_by_index),
            rescue_order=rescue_order,
            evacuation_area_lop_index=evac_index,
            live_victim_count=live_victim_count,
            exit_bonus=exit_bonus,
            showed_up=showed_up,
        )

        return self._save_scored(
            request,
            stage,
            run,
            judge_log={
                "LoPs": lops,
                "tiles": scored_by_index,
                "rescueOrder": rescue_order,
                "exitBonus": exit_bonus,
                "showedUp": showed_up,
            },
            raw_score=result["raw_score"],
            score=result["score"],
        )

    def _context(self, stage, run):
        definition = normalize_line_map_definition(run.map.definition or {}, instance=run.map)
        path = build_line_path_tiles(definition, entry_rules=_is_line_entry(stage.league))
        victims = definition.get("victims") or {}
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "path_tiles": path,
            "judge_log": run.judge_log or {},
            "checkpoint_count": _checkpoint_count(path),
            "max_live_victims": int(victims.get("live") or 0),
            "max_dead_victims": int(victims.get("dead") or 0),
            "locked": run.status in LOCKED_JUDGE_RUN_STATUSES,
        }
