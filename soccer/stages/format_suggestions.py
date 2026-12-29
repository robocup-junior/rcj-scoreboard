"""Tournament format suggestions from team count and pitch time (pure; no DB access).

Match counts mirror the fixture generators: round robin pads odd groups with a phantom
seat that never becomes a match, Swiss byes take no pitch, and a single-elim bracket
seeded full from the previous stage plays ``size - 1`` matches plus the optional bronze.
"""

from dataclasses import dataclass

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from soccer.models.config import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    max_rounds_for,
)

MIN_TEAMS_FOR_GROUPS = 6
MIN_TEAMS_FOR_SWISS = 4
MAX_GROUP_SIZE = 5


@dataclass(frozen=True)
class StageSuggestion:
    """One stage to create; exactly one of the type fields is set, as on ``SoccerStageConfig``.

    ``num_qualifiers`` is how many entries advance to the next stage (``None`` on the last).
    """

    name: str
    stage_type: str
    match_count: int
    rr_legs: int | None = None
    swiss_rounds: int | None = None
    se_bracket_size: int | None = None
    group_sizes: tuple[int, ...] = ()
    num_qualifiers: int | None = None

    @property
    def key(self) -> str:
        if self.stage_type == STAGE_TYPE_SWISS:
            return f"swiss{self.swiss_rounds}"
        if self.stage_type == STAGE_TYPE_SINGLE_ELIM:
            return f"se{self.se_bracket_size}"
        if self.group_sizes:
            return f"groups{len(self.group_sizes)}"
        return f"rr{self.rr_legs}"

    @property
    def summary(self) -> str:
        if self.stage_type == STAGE_TYPE_SWISS:
            text = ngettext("%(count)s round", "%(count)s rounds", self.swiss_rounds)
            return text % {"count": self.swiss_rounds}
        if self.stage_type == STAGE_TYPE_SINGLE_ELIM:
            with_bronze = self.match_count == self.se_bracket_size
            return _("knockout + 3rd place") if with_bronze else _("knockout")
        if self.group_sizes:
            low, high = min(self.group_sizes), max(self.group_sizes)
            sizes = str(low) if low == high else f"{low}-{high}"
            return _("%(count)s groups of %(sizes)s") % {
                "count": len(self.group_sizes),
                "sizes": sizes,
            }
        return _("everyone plays everyone")


@dataclass(frozen=True)
class FormatSuggestion:
    """A whole format. ``fits`` is ``None`` when field time is unknown.

    ``matches_per_team`` is the number every team is guaranteed (the knockout is not).
    """

    label: str
    stages: tuple[StageSuggestion, ...]
    matches_per_team: int
    pitch_minutes: int | float
    fits: bool | None

    @property
    def key(self) -> str:
        """Stable across requests while the inputs that shape the format are unchanged."""
        return "-".join(stage.key for stage in self.stages)

    @property
    def match_count(self) -> int:
        return sum(stage.match_count for stage in self.stages)

    @property
    def pitch_time(self) -> str:
        return format_minutes(self.pitch_minutes)


def format_minutes(minutes) -> str:
    """``95 -> "1 h 35 min"``, ``45 -> "45 min"``, ``120 -> "2 h"`` (rounded to whole minutes)."""
    hours, mins = divmod(round(minutes), 60)
    if not hours:
        return _("%(minutes)s min") % {"minutes": mins}
    text = _("%(hours)s h %(minutes)s min") if mins else _("%(hours)s h")
    return text % {"hours": hours, "minutes": mins}


def round_robin_matches(n: int) -> int:
    return n * (n - 1) // 2


def swiss_matches(n: int, rounds: int) -> int:
    # An odd field sits one team out per round on a bye, which needs no pitch.
    return rounds * (n // 2)


def single_elim_matches(bracket_size: int, *, third_place_match: bool) -> int:
    """A full bracket; the bronze match needs both semi-finals, i.e. a bracket of 4 or more."""
    return bracket_size - 1 + (third_place_match and bracket_size >= 4)


def swiss_rounds_for(n: int) -> int:
    """``ceil(log2 n) + 1`` rounds, capped where a rematch would become forced."""
    return min((n - 1).bit_length() + 1, max_rounds_for(n))


def group_sizes_for(n: int) -> tuple[int, ...]:
    """Fewest groups of at most 5, balanced to within one team (largest first)."""
    groups = -(-n // MAX_GROUP_SIZE)
    base, extra = divmod(n, groups)
    return (base + 1,) * extra + (base,) * (groups - extra)


def knockout_size_for(n: int) -> int:
    """Top 8 once at most half the field advances, else top 4."""
    return 8 if n >= 16 else 4


def suggest_formats(
    n_teams: int,
    n_fields: int,
    available_minutes,
    slot_minutes,
    *,
    third_place_match: bool = True,
) -> list[FormatSuggestion]:
    """Candidate formats for ``n_teams``, ranked: fits first, then most matches per team.

    ``available_minutes`` is playable time per field across the tournament and
    ``slot_minutes`` one match plus its changeover. Either of ``n_fields`` /
    ``available_minutes`` missing or zero makes every ``fits`` ``None``.
    """
    capacity = available_minutes * n_fields if n_fields and available_minutes else None
    seen = set()
    suggestions = []
    for label, stages, per_team in _candidates(n_teams, third_place_match=third_place_match):
        suggestion = _build(label, stages, per_team, slot_minutes, capacity)
        if suggestion.key not in seen:
            seen.add(suggestion.key)
            suggestions.append(suggestion)
    return sorted(suggestions, key=_rank)


_FIT_RANK = {True: 0, None: 1, False: 2}


def _rank(suggestion: FormatSuggestion):
    return (
        _FIT_RANK[suggestion.fits],
        -suggestion.matches_per_team,
        suggestion.match_count,
        suggestion.key,
    )


def _build(label, stages, per_team, slot_minutes, capacity) -> FormatSuggestion:
    pitch_minutes = sum(stage.match_count for stage in stages) * slot_minutes
    fits = None if capacity is None else pitch_minutes <= capacity
    return FormatSuggestion(label, tuple(stages), per_team, pitch_minutes, fits)


def _candidates(n, *, third_place_match):
    """``(label, stages, guaranteed matches per team)`` for every format that suits ``n``. The
    stage names are stored and stay English."""
    if n >= 2:
        everyone = StageSuggestion(
            "Round robin",  # not translated: stored
            STAGE_TYPE_ROUND_ROBIN,
            round_robin_matches(n),
            rr_legs=1,
        )
        yield _("Round robin"), [everyone], n - 1
    knockout = knockout_size_for(n)
    finals = StageSuggestion(
        f"Finals (top {knockout})",  # not translated: stored
        STAGE_TYPE_SINGLE_ELIM,
        single_elim_matches(knockout, third_place_match=third_place_match),
        se_bracket_size=knockout,
    )
    if n >= MIN_TEAMS_FOR_GROUPS:
        sizes = group_sizes_for(n)
        groups = StageSuggestion(
            "Groups",  # not translated: stored
            STAGE_TYPE_ROUND_ROBIN,
            sum(round_robin_matches(size) for size in sizes),
            rr_legs=1,
            group_sizes=sizes,
            num_qualifiers=knockout,
        )
        yield _("Groups + knockout"), [groups, finals], min(sizes) - 1
    if n >= MIN_TEAMS_FOR_SWISS:
        rounds = swiss_rounds_for(n)
        swiss = StageSuggestion(
            "Swiss",  # not translated: stored
            STAGE_TYPE_SWISS,
            swiss_matches(n, rounds),
            swiss_rounds=rounds,
            num_qualifiers=knockout,
        )
        # With an odd field, some team sits out one round on a bye.
        yield _("Swiss + knockout"), [swiss, finals], rounds - n % 2
