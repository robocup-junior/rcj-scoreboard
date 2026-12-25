"""How long a match and a league's slot last, the rest gaps, and referee staffing."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import DateTimeField, ExpressionWrapper, F
from django.db.models.functions import Coalesce

from core.models import Stage
from soccer.models import Match, ScheduleTemplate, SoccerStageConfig
from soccer.schedule.grid import resolve_anchor


@dataclass(frozen=True)
class MatchTiming:
    """``slot_duration`` is what the scheduler reserves; period and half-time drive the live clock."""

    slot_duration: datetime.timedelta
    period_duration: datetime.timedelta
    half_time_duration: datetime.timedelta

    @property
    def play_duration(self) -> datetime.timedelta:
        return self.period_duration * 2


def league_slot(league) -> datetime.timedelta:
    """The league's slot length, else the tournament's: the grid step, and how long a match
    without its own length takes."""
    override = getattr(league, "schedule_overrides", None)
    if override is not None and override.match_duration is not None:
        return override.match_duration
    return league.tournament.schedule_template.default_match_duration


def effective_match_duration(match: Match) -> datetime.timedelta:
    """The match's own length, else its league's slot. ``match_duration_expression`` is the
    SQL copy; change both together."""
    return match.duration if match.duration is not None else league_slot(match.stage.league)


def match_duration_expression() -> Coalesce:
    """``effective_match_duration`` of a ``Match`` row, for queries."""
    return Coalesce(
        "duration",
        "stage__league__schedule_overrides__match_duration",
        "stage__league__tournament__schedule_template__default_match_duration",
    )


def match_finish_expression() -> ExpressionWrapper:
    """When a ``Match`` row finishes, for queries: a match of any length, found by its end."""
    return ExpressionWrapper(
        F("scheduled_start") + match_duration_expression(), output_field=DateTimeField()
    )


def match_span(match: Match) -> tuple[datetime.datetime, datetime.datetime]:
    """``(start, end)`` of a match that has a time."""
    return match.scheduled_start, match.scheduled_start + effective_match_duration(match)


def league_grid_anchor(league, window_starts: list[datetime.time]) -> datetime.time | None:
    override = getattr(league, "schedule_overrides", None)
    return resolve_anchor(
        league_anchor=override.grid_anchor if override is not None else None,
        tournament_anchor=league.tournament.schedule_template.grid_anchor,
        window_starts=window_starts,
    )


def rest_gap(league) -> datetime.timedelta:
    """The least free time a team should get between two matches (0 = off)."""
    return datetime.timedelta(minutes=league.tournament.schedule_template.rest_threshold_minutes)


def short_notice_gap(league) -> datetime.timedelta:
    """How soon from now a created, moved or published item counts as short notice (0 = off)."""
    return datetime.timedelta(minutes=league.tournament.schedule_template.short_notice_minutes)


def effective_match_timing(match: Match) -> MatchTiming:
    template = match.stage.league.tournament.schedule_template
    slot = effective_match_duration(match)
    period, half_time = template.default_period_duration, template.default_half_time_duration
    if slot > datetime.timedelta(0) and period * 2 + half_time > slot:
        # A short per-match override must not advertise a live clock longer than its slot.
        # Whole seconds keep the serialised period and play fields consistent; a zero slot
        # carries no usable override, so the template clock stands.
        period = datetime.timedelta(seconds=max(int(slot.total_seconds() // 2), 1))
        half_time = datetime.timedelta(0)
    return MatchTiming(slot, period, half_time)


def referees_needed_by_stage(stages) -> dict[int, int]:
    """``{stage pk: referees each of its matches should have}``: the stage's own count (0 needs
    none), else the tournament's."""
    stages = list(stages)
    own = dict(
        SoccerStageConfig.objects.filter(
            stage__in=stages, referees_per_match__isnull=False
        ).values_list("stage_id", "referees_per_match")
    )
    return {
        stage.pk: own[stage.pk] if stage.pk in own else _tournament_referees(stage)
        for stage in stages
    }


def referees_needed(stage: Stage) -> int:
    """:func:`referees_needed_by_stage` of one stage."""
    return referees_needed_by_stage([stage])[stage.pk]


def _tournament_referees(stage) -> int:
    try:
        return stage.league.tournament.schedule_template.referees_per_match
    except ScheduleTemplate.DoesNotExist:
        return 1


MAX_REFEREES_PER_MATCH = 5


def referee_staffing_for(stage: Stage) -> tuple[int, int]:
    """``(minimum, maximum)`` referees per match of ``stage`` for the referee planner.

    The minimum is :func:`referees_needed`. The maximum is the stage's own, else the
    tournament's, else one more than the minimum; never above 5 and never below the minimum.
    """
    least = referees_needed(stage)
    config = SoccerStageConfig.objects.filter(stage=stage).only("referees_per_match_max").first()
    most = config.referees_per_match_max if config is not None else None
    if most is None:
        most = stage.league.tournament.schedule_template.referees_per_match_max
    if most is None:
        most = least + 1
    return least, max(least, min(most, MAX_REFEREES_PER_MATCH))
