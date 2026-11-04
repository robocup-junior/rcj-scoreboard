"""Stage progress board: which matches are done, grouped by round or group."""

from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import StageEntry
from core.roles import Cap
from core.team_reach import attach_reach
from core.todo import TodoContext, league_todo, next_step
from soccer import publishing, run_state
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.published import published_view
from soccer.scoring import result_text
from soccer.views import autoplace

SCORE_SEPARATOR = "\N{EN DASH}"


def _group_by(matches, key):
    sections = {}
    for match in matches:
        sections.setdefault(key(match), []).append(match)
    return sections


def _numbered_sections(sections, label, missing_label):
    """``(title, matches)`` pairs in ascending key order, the ``None`` bucket last."""
    ordered = sorted(sections.items(), key=lambda item: (item[0] is None, item[0] or 0))
    return [(missing_label if key is None else f"{label} {key}", ms) for key, ms in ordered]


def _swiss_round_index(match):
    # Not enforced in the DB: flipping a stage to Swiss can leave rows without a round.
    return match.stage_round.index if match.stage_round_id else None


def _se_round_label(code: str) -> str:
    """Round label from an SE code ``"{abbrev}#{order}:{F|3RD|PO|SF1|QF1|R16:1}"``."""
    _, has_suffix, suffix = code.partition(":")
    if not has_suffix:
        return code
    if suffix == "F":
        return "Final"
    if suffix == "3RD":
        return "Third place"
    if suffix == "PO":
        return "Play-off"
    if suffix.startswith("SF"):
        return "Semi-finals"
    if suffix.startswith("QF"):
        return "Quarter-finals"
    if suffix.startswith("R"):
        return f"Round of {suffix[1:].partition(':')[0]}"
    return suffix


def _sections(stage, matches):
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _numbered_sections(_group_by(matches, lambda m: m.group), "Group", "Ungrouped")
    if stage.stage_type == STAGE_TYPE_SWISS:
        grouped = _group_by(matches, _swiss_round_index)
        return _numbered_sections(grouped, "Round", "Unscheduled round")
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        # First-appearance order of the sequence-ordered matches follows the bracket.
        return list(_group_by(matches, lambda m: _se_round_label(m.code)).items())
    return [("All matches", matches)]


def _initials(person):
    first = (person.first_name or "").strip()[:1]
    last = (person.last_name or "").strip()[:1]
    return (first + last).upper()


def _row(match, cap=None, *, public=False):
    initials = (_initials(mr.referee) for mr in match.match_referees.all())
    has_result = match.home_goals is not None and match.away_goals is not None
    return {
        "code": match.code,
        "home_team": match.home_team if match.home_team_id else None,
        "away_team": match.away_team if match.away_team_id else None,
        "status": match.status,
        "status_display": match.status_label,
        "home_label": match.public_home_label if public else match.home_label,
        "away_label": match.public_away_label if public else match.away_label,
        "field_name": match.field.name if match.field_id else "",
        "scheduled_start": match.scheduled_start,
        "is_unplaced": match.is_unscheduled,
        "referee_initials": ", ".join(filter(None, initials)),
        "result_label": result_text(match, cap, separator=SCORE_SEPARATOR) if has_result else "",
    }


def stage_match_sections(stage, *, with_reach=False, public=False):
    """``(matches, [(title, rows)])`` for the stage's non-bye matches, in sequence order.

    ``with_reach`` also loads the teams' Discord/phone contacts in one query (#384).
    ``public`` is for callers without ``schedule.view``: only published matches, as the
    published version shows them (snapshot values, hidden placeholders as "Opponent to be
    decided"); internal matches and unpublished changes never reach them.
    """
    queryset = Match.objects.filter(stage=stage, is_bye=False)
    if public:
        queryset = queryset.published()
    matches = list(
        queryset.select_related("stage_round", "home_team", "away_team", "field")
        .prefetch_related("match_referees__referee")
        .order_by("sequence", "id")
    )
    if public:
        matches = published_view(matches)
    if with_reach:
        attach_reach(t for m in matches for t in (m.home_team, m.away_team) if t is not None)
    cap = stage.league.goal_diff_cap
    return matches, [
        (title, [_row(m, cap, public=public) for m in ms])
        for title, ms in _sections(stage, matches)
    ]


def unplaced_count(matches) -> int:
    return sum(1 for m in matches if m.is_unscheduled)


def rerunnable_count(matches) -> int:
    """Matches "Clear the schedule and re-run" would clear: still to be played, with a time or field."""
    return sum(
        1
        for m in matches
        if m.status == Match.Status.SCHEDULED and (m.scheduled_start or m.field_id)
    )


class StageProgressView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    template_name = "soccer/progress.html"
    required_caps = Cap.SCHEDULE_VIEW

    def _todo_next(self):
        if self.tournament.is_archived:
            return None
        todo_ctx = TodoContext.load(
            self.tournament, staff=self.staff, leagues=[self.league], setup=False
        )
        items = [
            item
            for item in league_todo(self.league, ctx=todo_ctx)
            if item.stage is not None and item.stage.pk == self.stage.pk
        ]
        return next_step(items, self.staff)

    def get_context_data(self, **kwargs):
        stage = self.stage
        state = run_state.get_stage_run_state(stage)
        caps = self.staff.caps(self.league)
        matches, sections = stage_match_sections(stage, with_reach=Cap.TEAMS_REACH_VIEW in caps)
        can_schedule = Cap.SCHEDULE_EDIT in caps
        # Auto-place lands here (#376): its one-shot report sits above the match list.
        # Only a GET consumes it: a HEAD (link preview, uptime check) must not eat the report.
        report = (
            autoplace.pop_report(self.request, stage)
            if can_schedule and self.request.method == "GET"
            else None
        )
        return super().get_context_data(
            autoplace_report=report,
            autoplace_fixes=autoplace.unplaced_fixes(stage, report) if report else [],
            run_state=state,
            reported_count=state.total - state.blocking_count,
            sections=sections,
            unscheduled_count=unplaced_count(matches),
            rerunnable_count=rerunnable_count(matches),
            # Only read by the no-fixtures empty state, which picks the next setup step.
            active_entry_count=(
                stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
                if state.total == 0
                else None
            ),
            # Matches added to a published round wait for "Publish this one too?".
            prompts=publishing.pending_prompts(stage) if can_schedule else [],
            changes_count=publishing.changed_count(self.tournament, stage=stage)
            if can_schedule
            else 0,
            # The one primary action, from the to-do engine (#386).
            todo_next=self._todo_next(),
            **kwargs,
        )
