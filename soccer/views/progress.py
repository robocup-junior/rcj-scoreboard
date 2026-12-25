"""Stage progress board: which matches are done, grouped by round or group."""

from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import StageEntry
from core.publish.bar import match_changes
from core.roles import Cap
from core.setup.todo import TodoContext, league_todo, next_step
from core.teams.reach import attach_reach
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.publish.snapshot import published_view
from soccer.results.scoring import result_rule, result_text
from soccer.stages import run_state
from soccer.stages.sections import sections
from soccer.views import autoplace

SCORE_SEPARATOR = "\N{EN DASH}"


def _initials(person):
    first = (person.first_name or "").strip()[:1]
    last = (person.last_name or "").strip()[:1]
    return (first + last).upper()


def _row(match, cap=None, *, public=False):
    initials = (_initials(mr.referee.person) for mr in match.match_referees.all())
    has_result = match.home_goals is not None and match.away_goals is not None
    return {
        "code": match.code,
        "home_team": match.home_team if match.home_team_id else None,
        "away_team": match.away_team if match.away_team_id else None,
        "number": match.number,
        "status": match.status,
        "status_display": match.status_label,
        "home_label": match.public_home_label if public else match.home_label,
        "away_label": match.public_away_label if public else match.away_label,
        "field_name": match.field.name if match.field_id else "",
        "scheduled_start": match.scheduled_start,
        "is_unplaced": match.is_unscheduled,
        "referee_initials": ", ".join(filter(None, initials)),
        "result_label": result_text(match, cap, separator=SCORE_SEPARATOR) if has_result else "",
        "result_rule": result_rule(match, cap),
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
        .prefetch_related("match_referees__referee__person")
        .order_by("sequence", "id")
    )
    if public:
        matches = published_view(matches)
    if with_reach:
        attach_reach(t for m in matches for t in (m.home_team, m.away_team) if t is not None)
    cap = stage.league.goal_diff_cap
    return matches, [
        (title, [_row(m, cap, public=public) for m in ms]) for title, ms in sections(stage, matches)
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
        counts = run_state.match_counts(stage)
        caps = self.staff.caps(self.league)
        can_schedule = Cap.SCHEDULE_EDIT in caps
        # Internal matches are for schedule editors; a schedule viewer sees the published ones (Q6).
        matches, sections = stage_match_sections(
            stage, with_reach=Cap.TEAMS_REACH_VIEW in caps, public=not can_schedule
        )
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
            run_state=counts,
            reported_count=counts["total"] - counts["blocking_count"],
            sections=sections,
            unscheduled_count=unplaced_count(matches),
            rerunnable_count=rerunnable_count(matches),
            # Only read by the no-fixtures empty state, which picks the next setup step.
            active_entry_count=(
                stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
                if counts["total"] == 0
                else None
            ),
            # Matches added to a published round wait for "Publish this one too?".
            prompts=publishing.pending_prompts(stage) if can_schedule else [],
            changes_count=match_changes(self.tournament, [stage.league_id])[0].get(stage.pk, 0)
            if can_schedule
            else 0,
            # The one primary action, from the to-do engine (#386).
            todo_next=self._todo_next(),
            **kwargs,
        )
