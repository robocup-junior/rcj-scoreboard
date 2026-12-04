"""Interactive tile-by-tile judge scoring view for Rescue Line runs.

Alternative, richer entry point next to :class:`rescue.views.runs.RescueRunEditView`'s
plain manual score form -- not a replacement. The manual form remains for
corrections/edge cases, exactly like the source CMS keeps quick admin score
edits (``routes/api/runs.js``) alongside its judge UI
(``public/javascripts/judge/line_2026.js``).

Client records which map items were scored at each path position, plus
LoP counts, victim-evacuation order and exit-bonus/showed-up flags, as the
judge taps through the tile grid. This view rebuilds the full scorable
item list from the stored map (see :func:`build_line_path_tiles`), takes
only a scored flag per item from the browser, recomputes the
authoritative score with the stage's rule set (:mod:`rescue.rules`) and
persists the cleaned log (``RescueRun.judge_log``, for re-scoring/audit), the
breakdown, the rule version and the computed ``score``/``raw_score``.
"""

from __future__ import annotations

from django.contrib import messages

from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.forms import normalize_line_map_definition
from rescue.judging_views import JudgeRunViewBase
from rescue.rules.adapters.line import (
    build_line_path_tiles,
    checkpoint_count,
    entry_rules,
)
from rescue.rules.service import NoRuleSet, rule_set_for


def _entry_rules(stage):
    try:
        return entry_rules(rule_set_for(stage).definition)
    except NoRuleSet:
        return False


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
        return self._score_with_rules(request, stage, run, payload)

    def _context(self, stage, run):
        definition = normalize_line_map_definition(run.map.definition or {}, instance=run.map)
        path = build_line_path_tiles(definition, entry_rules=_entry_rules(stage))
        victims = definition.get("victims") or {}
        return self._run_context(
            stage,
            run,
            path_tiles=path,
            judge_log=run.judge_log or {},
            checkpoint_count=checkpoint_count(path),
            max_live_victims=int(victims.get("live") or 0),
            max_dead_victims=int(victims.get("dead") or 0),
            victim_choices=[("LIVE", "Live"), ("DEAD", "Dead")],
            zone_choices=[("GREEN", "Green zone"), ("RED", "Red zone")],
        )
