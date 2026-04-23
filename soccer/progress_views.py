"""Stage progress view (#49).

Host-facing at-a-glance board: which matches in a stage are done,
which are outstanding. Grouped by round (Swiss / SE) or group (RR).
Each row links to the match-edit form (#27). Refresh is a plain
GET — no HTMX polling (explicit deferral per #49 spec).

Consumes :mod:`soccer.run_state` for count headers.
"""

from collections import OrderedDict

from django.views.generic import TemplateView

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from soccer import run_state
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, Match


def _rr_sections(matches):
    """Group RR matches by ``Match.group``. Returns a list of
    ``(section_title, matches)`` tuples, ordered by group number.
    """
    sections: OrderedDict[int | None, list[Match]] = OrderedDict()
    for m in matches:
        sections.setdefault(m.group, []).append(m)
    ordered = sorted(
        sections.items(),
        key=lambda item: (item[0] is None, item[0] or 0),
    )
    return [(f"Group {group}" if group is not None else "Ungrouped", ms) for group, ms in ordered]


def _swiss_sections(matches):
    """Group Swiss matches by ``stage_round.index``. Swiss matches
    always have a non-null ``stage_round`` (enforced in Match.clean).
    """
    sections: OrderedDict[int, list[Match]] = OrderedDict()
    for m in matches:
        index = m.stage_round.index
        sections.setdefault(index, []).append(m)
    return [(f"Round {idx}", ms) for idx, ms in sorted(sections.items())]


def _progress_sections(stage, matches):
    """Dispatch grouping by stage type. Always returns a list of
    ``(section_title, matches)`` tuples where matches are display-ordered.
    """
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _rr_sections(non_bye)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return _swiss_sections(non_bye)
    # SE lands in Task 6; flat list until then.
    return [("All matches", non_bye)]


class StageProgressView(EditorRequiredMixin, _StageScopedMixin, TemplateView):
    """Per-stage progress board. Editor-only; public equivalent is
    deferred to #30.

    The counts header (``reported`` / ``outstanding``) comes straight
    from :func:`soccer.run_state.get_stage_run_state` so completion
    semantics stay in one place with the standings (#47) and
    advance-stage (#51) views.
    """

    template_name = "soccer/progress.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        rs = run_state.get_stage_run_state(stage)
        ctx["run_state"] = rs
        ctx["reported_count"] = rs.total - rs.blocking_count
        matches = list(
            Match.objects.filter(stage=stage)
            .select_related("stage_round")
            .order_by("sequence", "id")
        )
        ctx["sections"] = _progress_sections(stage, matches)
        return ctx
