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
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match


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


def _se_round_label(code: str) -> str:
    """Derive a human round label from an SE match code.

    Codes emitted by ``soccer/fixtures/single_elim.py`` look like
    ``"{league_abbrev}#{stage_order}:{LABEL}"`` where LABEL is one of:
    ``F``, ``3RD``, ``SF{N}``, ``QF{N}``, or ``R{size}:{M}``.
    """
    try:
        _, suffix = code.split(":", 1)
    except ValueError:
        return code
    if suffix == "F":
        return "Final"
    if suffix == "3RD":
        return "Third place"
    if suffix.startswith("SF"):
        return "Semi-finals"
    if suffix.startswith("QF"):
        return "Quarter-finals"
    if suffix.startswith("R"):
        # 'R16:1' → '16'; 'R32:5' → '32'.
        size = suffix[1:].split(":", 1)[0]
        return f"Round of {size}"
    return suffix


def _se_sections(matches):
    """Group SE matches by a label derived from ``Match.code``. Section
    order follows first-appearance in ``matches`` (which is already
    ``sequence``-ordered), so the bracket flows naturally.
    """
    sections: OrderedDict[str, list[Match]] = OrderedDict()
    for m in matches:
        label = _se_round_label(m.code)
        sections.setdefault(label, []).append(m)
    return list(sections.items())


def _progress_sections(stage, matches):
    """Dispatch grouping by stage type. Always returns a list of
    ``(section_title, matches)`` tuples where matches are display-ordered.
    """
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _rr_sections(non_bye)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return _swiss_sections(non_bye)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return _se_sections(non_bye)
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
