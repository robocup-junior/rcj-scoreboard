"""Stage progress view (#49).

Host-facing at-a-glance board: which matches in a stage are done,
which are outstanding. Grouped by round (Swiss / SE) or group (RR).
Each row links to the match-edit form (#27). Refresh is a plain
GET — no HTMX polling (explicit deferral per #49 spec).

Consumes :mod:`soccer.run_state` for count headers.
"""

from django.views.generic import TemplateView

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from core.scopes import can_edit_tournament
from core.swiss_round_views import build_next_round_plan
from soccer import run_state
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match

SCORE_SEPARATOR = "\N{EN DASH}"


def _numbered_sections(matches, key, prefix, none_title):
    """Group ``matches`` by the int-or-None ``key(match)``, ordered by
    number with the ``None`` section last. Returns a list of
    ``(section_title, matches)`` tuples titled ``"{prefix} {n}"``
    (or ``none_title`` for the ``None`` section).
    """
    sections: dict[int | None, list[Match]] = {}
    for m in matches:
        sections.setdefault(key(m), []).append(m)
    ordered = sorted(
        sections.items(),
        key=lambda item: (item[0] is None, item[0] or 0),
    )
    return [(f"{prefix} {n}" if n is not None else none_title, ms) for n, ms in ordered]


def _rr_sections(matches):
    """Group RR matches by ``Match.group``, ordered by group number."""
    return _numbered_sections(matches, lambda m: m.group, "Group", "Ungrouped")


def _swiss_sections(matches):
    """Group Swiss matches by ``stage_round.index``. Swiss matches
    normally have a non-null ``stage_round`` (enforced in
    ``Match.clean``), but that invariant is not DB-level — a host
    flipping ``Stage.stage_type`` from RR/SE to Swiss can leave
    existing rows with ``stage_round_id=NULL``. Defend by putting
    those rows into an ``"Unscheduled round"`` section so the view
    renders instead of 500-ing.
    """
    return _numbered_sections(
        matches,
        lambda m: m.stage_round.index if m.stage_round_id else None,
        "Round",
        "Unscheduled round",
    )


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
    sections: dict[str, list[Match]] = {}
    for m in matches:
        label = _se_round_label(m.code)
        sections.setdefault(label, []).append(m)
    return list(sections.items())


def _referee_initials(match):
    """Comma-separated initials for each referee assigned to ``match``."""
    parts = []
    for mr in match.match_referees.all():
        fn = (mr.referee.first_name or "").strip()
        ln = (mr.referee.last_name or "").strip()
        initials = (fn[:1] + ln[:1]).upper()
        if initials:
            parts.append(initials)
    return ", ".join(parts)


def _result_label(match):
    """Compact score label for matches with entered goals."""
    if match.home_goals is None or match.away_goals is None:
        return ""
    return f"{match.home_goals}{SCORE_SEPARATOR}{match.away_goals}"


def _row(match):
    """Display-ready row dict for a match. Keeps the template dumb."""
    return {
        "code": match.code,
        "status": match.status,
        "status_display": match.get_status_display(),
        "home_label": (match.home_team.name if match.home_team_id else match.home_placeholder),
        "away_label": (match.away_team.name if match.away_team_id else match.away_placeholder),
        "venue_name": match.venue.name if match.venue_id else "",
        "scheduled_start": match.scheduled_start,
        "referee_initials": _referee_initials(match),
        "result_label": _result_label(match),
    }


def _progress_sections(stage, matches):
    """Dispatch grouping by stage type. Always returns a list of
    ``(section_title, rows)`` tuples where rows are display-ready dicts
    (see :func:`_row`) in display order.
    """
    non_bye = [m for m in matches if not m.is_bye]
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        grouped = _rr_sections(non_bye)
    elif stage.stage_type == STAGE_TYPE_SWISS:
        grouped = _swiss_sections(non_bye)
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        grouped = _se_sections(non_bye)
    else:
        grouped = [("All matches", non_bye)]
    return [(title, [_row(m) for m in ms]) for title, ms in grouped]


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
            .select_related("stage_round", "home_team", "away_team", "venue")
            .prefetch_related("match_referees__referee")
            .order_by("sequence", "id")
        )
        ctx["sections"] = _progress_sections(stage, matches)
        # Unscheduled-match callout: any SCHEDULED non-bye match
        # without a `scheduled_start` exists in the stage but has no
        # time/venue assigned. Without this signal, hosts new to the
        # workflow see match codes + teams + status but no times, and
        # may not realise auto-place is the missing step.
        ctx["unscheduled_count"] = sum(
            1
            for m in matches
            if not m.is_bye and m.status == Match.Status.SCHEDULED and m.scheduled_start is None
        )
        ctx["is_host"] = can_edit_tournament(self.request.user, self.tournament)
        # Hide the "Generate next round" CTA when the next round can't
        # actually be generated right now (no round 1 yet, max reached, a
        # round still in progress). The host can still reach the confirm
        # page via direct URL; this just removes a dead-end click path
        # from the Progress chrome. Only computed for Swiss stages -- the
        # planner does a few small DB reads, no need to spend them on RR/SE.
        if ctx["is_host"] and stage.stage_type == STAGE_TYPE_SWISS:
            ctx["next_round_actionable"] = build_next_round_plan(stage).can_generate
        else:
            ctx["next_round_actionable"] = False
        return ctx
