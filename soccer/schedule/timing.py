"""How long a match and a league's slot last, the rest gaps, and referee staffing."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import DateTimeField, ExpressionWrapper, F
from django.db.models.functions import Coalesce
from django.utils.translation import gettext as _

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


def effective_match_duration(match: Match) -> datetime.timedelta:
    """Resolve the match override, league override, then tournament default.
    ``match_finish_expression`` is its SQL copy for queries; change both together."""
    if match.duration is not None:
        return match.duration
    league = match.stage.league
    override = getattr(league, "schedule_overrides", None)
    if override is not None and override.match_duration is not None:
        return override.match_duration
    return league.tournament.schedule_template.default_match_duration


def match_finish_expression() -> ExpressionWrapper:
    """When a ``Match`` row finishes, as a query expression: its start plus
    ``effective_match_duration``, so a query can find a match of any length by its end."""
    return ExpressionWrapper(
        F("scheduled_start")
        + Coalesce(
            "duration",
            "stage__league__schedule_overrides__match_duration",
            "stage__league__tournament__schedule_template__default_match_duration",
        ),
        output_field=DateTimeField(),
    )


def league_slot(league) -> datetime.timedelta:
    """The league's own slot length: the grid step. A per-match slot never changes it."""
    override = getattr(league, "schedule_overrides", None)
    if override is not None and override.match_duration is not None:
        return override.match_duration
    return league.tournament.schedule_template.default_match_duration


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


def referees_per_match_for(stage: Stage) -> tuple[int, str]:
    """``(count, source)`` auto-place uses for ``stage``; source is ``"stage"`` or ``"tournament"``.

    A stage's own ``SoccerStageConfig.referees_per_match`` wins over the tournament's schedule
    setting.
    """
    config = SoccerStageConfig.objects.filter(stage=stage).only("referees_per_match").first()
    if config is not None and config.referees_per_match is not None:
        return config.referees_per_match, "stage"
    try:
        return stage.league.tournament.schedule_template.referees_per_match, "tournament"
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            _("Tournament has no ScheduleTemplate; cannot schedule automatically.")
        ) from exc


MAX_REFEREES_PER_MATCH = 5


def referee_staffing_for(stage: Stage) -> tuple[int, int]:
    """``(minimum, maximum)`` referees per match of ``stage`` for the referee planner.

    The minimum is :func:`referees_per_match_for`. The maximum is the stage's own, else the
    tournament's, else one more than the minimum; never above 5 and never below the minimum.
    """
    least = referees_per_match_for(stage)[0]
    config = SoccerStageConfig.objects.filter(stage=stage).only("referees_per_match_max").first()
    most = config.referees_per_match_max if config is not None else None
    if most is None:
        most = stage.league.tournament.schedule_template.referees_per_match_max
    if most is None:
        most = least + 1
    return least, max(least, min(most, MAX_REFEREES_PER_MATCH))
