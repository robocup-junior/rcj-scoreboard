"""How important a match is, 0 to 1: the ONE importance value (#382, #388).

Everything that cares about important matches reads this: the referee planner and its solver
(#382), the auto-place confirm page and Progress, and the referee workload tie-break (#388).

A match is *important* when its value is at least ``IMPORTANT_AT``. The default value:

- a knockout match: always important (a final 1.0, a third-place match or semi-final 0.8, a
  quarter-final 0.6, anything earlier 0.5);
- a Swiss, round-robin or group match that can still decide who qualifies: ``DECISIVE_SCORE``;
- any other Swiss, round-robin or group match: 0.2 to 0.4 (later Swiss rounds count more).

"Can still decide who qualifies" is read from the standings and the stage's number of
qualifiers (the places the next stage takes, ``soccer.stages.intake.cut_for``). From the points on the table and each
team's remaining matches, a team's final points lie between a floor (it loses everything) and
a ceiling (it wins everything). A team is *clinched* when fewer than N other teams could still
reach its floor, and *eliminated* when at least N other teams are already above its ceiling;
ties count as undecided, because the tie-breakers are not known yet. A match is decisive when
one of its teams is neither clinched nor eliminated now, and winning this match would clinch
it or losing it would eliminate it. So an early round never is (nobody can be settled by one
result), and the last rounds are for the teams near the cut. A team that is already settled,
or far from the line, adds nothing.

A match whose teams are not known yet (a later Swiss round) is judged as if the standings stood
still: it is decisive when any team of the stage would be.

The host can set a value by hand (``Match.importance_override``); it wins over all of the above.

Cost: one ``ImportanceContext`` loads each stage (or group) once, two queries plus the standings;
every match of it then costs a loop over the teams. Pass the same context for many matches, and
load ``stage`` and ``stage_round`` with the matches (``match_importances`` does this).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import prefetch_related_objects
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.models import StageEntry
from soccer.fixtures.single_elim import round_bucket
from soccer.models import (
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)

#: A value at or above this is "important".
IMPORTANT_AT = 0.5

KNOCKOUT_SCORES = {"F": 1.0, "3RD": 0.8, "SF": 0.8, "QF": 0.6, "R16": 0.5}
KNOCKOUT_OTHER = 0.5
KNOCKOUT_NAMES = {
    "F": gettext_lazy("Final"),
    "3RD": gettext_lazy("Third place"),
    "SF": gettext_lazy("Semi-final"),
    "QF": gettext_lazy("Quarter-final"),
    "R16": gettext_lazy("Round of 16"),
}
SWISS_BASE, SWISS_SPAN = 0.3, 0.1
GROUP_SCORE = 0.2
DECISIVE_SCORE = 0.6
DECISIVE = "decisive"  # the last part of a reason, see ``why_text``
#: What the "Normal" and "Important" choices of the match editor store.
MANUAL_NORMAL, MANUAL_IMPORTANT = 0.2, 0.8
#: The hand-set choices (the calendar's match panel): blank works the value out again.
CHOICES = [
    ("", gettext_lazy("Automatic")),
    ("normal", gettext_lazy("Normal")),
    ("important", gettext_lazy("Important")),
]
_CHOICE_VALUES = {"": None, "normal": MANUAL_NORMAL, "important": MANUAL_IMPORTANT}


def choice_of(value) -> str:
    """The choice a hand-set value (``Match.importance_override``) shows as."""
    if value is None:
        return ""
    return "important" if value >= IMPORTANT_AT else "normal"


def chosen_value(choice: str, current):
    """The value to store for ``choice``: the one it already shows as keeps ``current``, so a
    finer value set elsewhere stays. ``KeyError`` for a choice that is not one of ``CHOICES``."""
    value = _CHOICE_VALUES[choice]
    return current if choice == choice_of(current) else value


@dataclass(frozen=True)
class Importance:
    value: float
    #: What ``why_text`` puts into words, JSON-safe: a stored plan is read in any language.
    reason: tuple
    manual: bool = False

    @property
    def why(self) -> str:
        return why_text(self.reason)

    @property
    def important(self) -> bool:
        return self.value >= IMPORTANT_AT


def why_text(reason) -> str:
    """A match's importance in words, in the reader's language. ``reason``: ``("manual",)``,
    ``("knockout", bucket)``, ``("swiss", round, rounds)``, ``("group",)`` or ``("round_robin",)``,
    the last three with ``DECISIVE`` added when the match can decide who qualifies."""
    if isinstance(reason, str):
        return reason  # a plan stored before the reasons were
    kind, *facts = reason
    if kind == "manual":
        return _("set by hand")
    if kind == "knockout":
        name = KNOCKOUT_NAMES.get(facts[0])
        return str(name) if name else _("Knockout round %(round)s") % {"round": facts[0]}
    if kind == "swiss":
        text = _("Swiss round %(round)s of %(total)s") % {"round": facts[0], "total": facts[1]}
    else:
        text = _("Group match") if kind == "group" else _("Round-robin match")
    if DECISIVE in facts:
        text += f" · {_('can decide who qualifies')}"
    return text


@dataclass(frozen=True)
class _Outlook:
    """What a stage (or group) table says about the qualification cut."""

    qualifiers: int
    points: dict[int, int]  # team id -> points now
    remaining: dict[int, int]  # team id -> matches still to play
    win: int
    loss: int

    def _range(self, team: int, fixed: dict[int, tuple[int, int]]) -> tuple[int, int]:
        """``(floor, ceiling)``: the final points if the team loses / wins all it has left."""
        if team in fixed:
            return fixed[team]
        left = self.remaining[team]
        return (
            self.points[team] + self.loss * left,
            self.points[team] + self.win * left,
        )

    def clinched(self, team: int, fixed: dict[int, tuple[int, int]] | None = None) -> bool:
        """Fewer than N others can still reach the team's floor (a tie counts as reaching it)."""
        fixed = fixed or {}
        floor = self._range(team, fixed)[0]
        threats = sum(
            1 for other in self.points if other != team and self._range(other, fixed)[1] >= floor
        )
        return threats < self.qualifiers

    def eliminated(self, team: int, fixed: dict[int, tuple[int, int]] | None = None) -> bool:
        """At least N others are strictly above the team's ceiling whatever happens."""
        fixed = fixed or {}
        ceiling = self._range(team, fixed)[1]
        ahead = sum(
            1 for other in self.points if other != team and self._range(other, fixed)[0] > ceiling
        )
        return ahead >= self.qualifiers

    def can_flip(
        self, team: int, opponent: int | None = None, remaining: int | None = None
    ) -> bool:
        """Whether this match can settle ``team``: it is undecided now, and winning would
        clinch a place or losing would end the chance. ``opponent`` is the other team of the
        match (its result is the mirror image); ``remaining`` counts the match itself and
        defaults to the team's remaining matches."""
        if team not in self.points:
            return False
        left = self.remaining[team] if remaining is None else remaining
        if left < 1 or self.clinched(team) or self.eliminated(team):
            return False
        p, w, lo = self.points[team], self.win, self.loss
        won = {team: (p + w + lo * (left - 1), p + w * left)}
        lost = {team: (p + lo * left, p + lo + w * (left - 1))}
        if opponent in self.points and self.remaining[opponent] >= 1:
            q, rest = self.points[opponent], self.remaining[opponent] - 1
            # The opponent's own result is fixed by the match; the rest of its games are open.
            won[opponent] = (q + lo + lo * rest, q + lo + w * rest)
            lost[opponent] = (q + w + lo * rest, q + w + w * rest)
        return self.clinched(team, won) or self.eliminated(team, lost)


@dataclass
class ImportanceContext:
    """Per-stage facts the value needs, loaded once and shared by every match of the stage."""

    _stage_facts: dict[int, tuple[str, int | None, int | None]] = field(default_factory=dict)
    _outlooks: dict[tuple[int, int | None], _Outlook | None] = field(default_factory=dict)

    def stage_facts(self, stage) -> tuple[str, int | None, int | None]:
        """``(stage_type, total Swiss rounds or None, qualifiers or None)``."""
        if stage.pk not in self._stage_facts:
            from soccer.stages.intake import cut_for

            rounds = (
                SoccerStageConfig.objects.filter(stage=stage)
                .values_list("swiss_rounds", flat=True)
                .first()
            )
            qualifiers = cut_for(stage)
            self._stage_facts[stage.pk] = (stage.stage_type, rounds, qualifiers)
        return self._stage_facts[stage.pk]

    def outlook(self, stage, group: int | None) -> _Outlook | None:
        """The table facts of the stage (or group), or None when there is no cut to read."""
        key = (stage.pk, group)
        if key not in self._outlooks:
            self._outlooks[key] = self._load_outlook(stage, group)
        return self._outlooks[key]

    def _load_outlook(self, stage, group):
        from soccer.results import standings

        stage_type, swiss_total, qualifiers = self.stage_facts(stage)
        if not qualifiers or stage_type == STAGE_TYPE_SINGLE_ELIM:
            return None
        rows = standings.compute(stage, group)
        if len(rows) <= qualifiers:
            return None  # everybody advances: nothing to decide
        entries = stage.entries.filter(status=StageEntry.Status.ACTIVE)
        if group is not None:
            entries = entries.filter(group=group)
        active = set(entries.values_list("team_id", flat=True))
        matches = stage.matches.exclude(status=Match.Status.CANCELLED)
        if group is not None:
            matches = matches.filter(group=group)
        unplayed: dict[int, int] = {}
        scheduled: dict[int, int] = {}
        for home, away, status, bye in matches.values_list(
            "home_team_id", "away_team_id", "status", "is_bye"
        ):
            for team in (home, away):
                if team is None:
                    continue
                scheduled[team] = scheduled.get(team, 0) + 1
                if status not in Match.REPORTED_STATUSES and not bye:
                    unplayed[team] = unplayed.get(team, 0) + 1
        remaining = {}
        for row in rows:
            team = row.team.pk
            if team not in active:
                remaining[team] = 0
                continue
            left = unplayed.get(team, 0)
            if stage_type == STAGE_TYPE_SWISS and swiss_total:
                # Swiss rounds are paired one at a time: the rounds not drawn yet still come.
                left += max(0, swiss_total - scheduled.get(team, 0))
            remaining[team] = left
        scheme = stage.league.scoring()
        return _Outlook(
            qualifiers=qualifiers,
            points={row.team.pk: row.points for row in rows},
            remaining=remaining,
            win=scheme.points_win,
            loss=scheme.points_loss,
        )


def match_importance(match, ctx: ImportanceContext | None = None) -> Importance:
    """The importance of ``match`` in [0, 1], with the reason in words."""
    if match.importance_override is not None:
        return Importance(float(match.importance_override), ("manual",), manual=True)
    ctx = ctx or ImportanceContext()
    stage = match.stage
    stage_type, swiss_total, _qualifiers = ctx.stage_facts(stage)
    if stage_type == STAGE_TYPE_SINGLE_ELIM:
        # The code is "<league>#<stage order>:<label>", and the label can hold a colon (R16:3).
        label = match.code.split(":", 1)[-1]
        bucket = round_bucket(label)
        value = KNOCKOUT_SCORES.get(bucket, KNOCKOUT_OTHER)
        return Importance(value, ("knockout", bucket))
    index = None
    if stage_type == STAGE_TYPE_SWISS:
        index = match.stage_round.index if match.stage_round_id else 1
        total = max(swiss_total or 0, index)
        value = SWISS_BASE + SWISS_SPAN * index / total
        reason = ("swiss", index, total)
    else:
        value, reason = GROUP_SCORE, ("group",) if match.group else ("round_robin",)
    if _is_decisive(match, ctx, stage, index, swiss_total):
        value = max(value, DECISIVE_SCORE)
        reason = (*reason, DECISIVE)
    return Importance(round(value, 3), reason)


def _is_decisive(match, ctx, stage, round_index, swiss_total) -> bool:
    outlook = ctx.outlook(stage, match.group)
    if outlook is None:
        return False
    home, away = match.home_team_id, match.away_team_id
    if home is None and away is None:
        if round_index is None or not swiss_total:
            return False
        # Not drawn yet: judged as if the standings stood still, every team playing the
        # rounds from this one to the last.
        left = max(1, swiss_total - round_index + 1)
        return any(outlook.can_flip(team, remaining=left) for team in outlook.points)
    return (home is not None and outlook.can_flip(home, away)) or (
        away is not None and outlook.can_flip(away, home)
    )


def match_importances(matches, ctx: ImportanceContext | None = None) -> dict[int, Importance]:
    """Match id -> importance for many matches, without a query per match."""
    matches = list(matches)
    prefetch_related_objects(matches, "stage__league", "stage_round")
    ctx = ctx or ImportanceContext()
    return {match.pk: match_importance(match, ctx) for match in matches}
