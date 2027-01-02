"""Which matches must wait for earlier rounds, feeders or a seed stage (#385)."""

from __future__ import annotations

import datetime

from django.utils.translation import gettext as _

from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.schedule.occupancy import _span
from soccer.schedule.timing import effective_match_duration, rest_gap

# Stage types whose later matches depend on earlier results: a Swiss round is paired from
# the previous round, a knockout match is fed by the earlier ones. Round robin is not.
_RESULT_ORDERED_STAGE_TYPES = frozenset({STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM})


def _stage_team_ends(stage) -> dict:
    """Ends of the stage's placed matches, for ordering (#385); see :func:`_team_ends`."""
    config = SoccerStageConfig.objects.filter(stage=stage).only("seed_source_stage").first()
    source = None
    if config is not None and config.seed_source_stage_id is not None:
        source = (
            Match.objects.filter(
                stage_id=config.seed_source_stage_id, scheduled_start__isnull=False, is_bye=False
            )
            .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
            )
        )
    placed = (
        Match.objects.filter(stage=stage, scheduled_start__isnull=False, is_bye=False)
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage_round",
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
    )
    return _team_ends(placed, source)


def _team_ends(placed, source=None) -> dict:
    """Ends of a stage's placed matches, and of its seed stage's (``source``; None: not seeded).

    ``{team_id: [(sequence, end), ...]}`` per team, ``{("round", index): [end, ...]}`` per
    Swiss round, and ``{"source": [end, ...]}`` for the stage the stage is seeded from.
    """
    ends: dict = {}
    if source is not None:
        ends["source"] = [_span(m)[1] for m in source]
    for m in placed:
        _record_team_end(ends, m, m.scheduled_start)
    return ends


def _record_team_end(ends, match, start) -> None:
    end = start + effective_match_duration(match)
    for tid in (match.home_team_id, match.away_team_id):
        if tid is not None:
            ends.setdefault(tid, []).append((match.sequence, end))
    if match.code:
        ends.setdefault(("code", match.code), []).append(end)
    if match.stage_round_id is not None:
        ends.setdefault(("round", match.stage_round.index), []).append(end)


def _feeder_codes(match) -> list[str]:
    """Codes of the matches whose winner or loser fills this match's open sides."""
    return [
        placeholder.removeprefix(prefix)
        for placeholder in (match.home_placeholder, match.away_placeholder)
        for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX)
        if placeholder.startswith(prefix)
    ]


def _dependency_floor(match, ends) -> datetime.datetime | None:
    """When the match may start at the earliest (#385).

    After either team's earlier-sequence matches in the stage (a knockout match's feeders),
    for a Swiss round after every match of the earlier rounds (it is paired from their
    results), and after every match of the stage this stage is seeded from.
    """
    floors = list(ends.get("source", ()))
    floors += [
        end
        for tid in (match.home_team_id, match.away_team_id)
        for sequence, end in ends.get(tid, ())
        if sequence < match.sequence
    ]
    # A knockout match whose side is still "Winner of X": after X (its pairing is pending).
    floors += [end for code in _feeder_codes(match) for end in ends.get(("code", code), ())]
    if match.stage_round_id is not None:
        floors += [
            end
            for key, round_ends in ends.items()
            if isinstance(key, tuple) and key[0] == "round" and key[1] < match.stage_round.index
            for end in round_ends
        ]
    return max(floors, default=None)


def _dependency_ceiling(match, state, *, rest=False) -> datetime.datetime | None:
    """Latest end before saved dependents, reserving untimed knockout games on the path.

    ``rest`` also reserves the gaps after those intervening games. The caller separately
    reserves this match's own outgoing gap, or describes the rest being waived.
    """
    starts = []
    teams = {match.home_team_id, match.away_team_id} - {None}
    for other in state.fixed_matches:
        if other.pk == match.pk or other.stage.stage_type not in _RESULT_ORDERED_STAGE_TYPES:
            continue
        if other.stage_id == match.stage_id:
            feeds = match.code in _feeder_codes(other)
            earlier_round = (
                match.stage_round_id is not None
                and other.stage_round_id is not None
                and match.stage_round.index < other.stage_round.index
            )
            earlier_team_match = match.sequence < other.sequence and teams & {
                other.home_team_id,
                other.away_team_id,
            }
            dependent = feeds or earlier_round or earlier_team_match
        else:
            config = getattr(other.stage, "soccer_config", None)
            dependent = config is not None and config.seed_source_stage_id == match.stage_id
        if dependent:
            starts.append(other.scheduled_start)
    if match.stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        untimed = {
            other.code: other
            for other in state.dependency_matches
            if other.stage_id == match.stage_id and other.scheduled_start is None
        }
        pending = [
            (other, other.scheduled_start, frozenset({other.pk}))
            for other in state.fixed_matches
            if other.stage_id == match.stage_id
        ]
        gap = rest_gap(match.stage.league) if rest else datetime.timedelta(0)
        while pending:
            other, deadline, path = pending.pop()
            for code in _feeder_codes(other):
                if code == match.code:
                    starts.append(deadline)
                elif (feeder := untimed.get(code)) is not None and feeder.pk not in path:
                    pending.append(
                        (
                            feeder,
                            deadline - effective_match_duration(feeder) - gap,
                            path | {feeder.pk},
                        )
                    )
    return min(starts, default=None)


def _unscheduled_source_matches(stage) -> list:
    """Matches of the stage this one is seeded from that could still be given a time (#385).

    Played matches without a time (entered by hand) do not block: their result is known.
    """
    config = SoccerStageConfig.objects.filter(stage=stage).only("seed_source_stage").first()
    if config is None or config.seed_source_stage_id is None:
        return []
    return list(
        Match.objects.filter(
            stage_id=config.seed_source_stage_id,
            status=Match.Status.SCHEDULED,
            scheduled_start__isnull=True,
            is_bye=False,
        ).select_related("stage")
    )


def _waits_for(match, unscheduled, source_unscheduled) -> str | None:
    """What the match waits for because that has no time yet, in words, or None (#385).

    The floor only knows matches that already have a time; an earlier Swiss round, a feeder
    match or the seed stage that is still unscheduled would let this match be placed first.
    """
    if source_unscheduled:
        return _("waits for stage %(stage)s to be scheduled") % {
            "stage": repr(source_unscheduled[0].stage.name)
        }
    rounds = [
        other.stage_round.index
        for other in unscheduled
        if match.stage_round_id is not None
        and other.stage_round_id is not None
        and other.stage_round.index < match.stage_round.index
    ]
    if rounds:
        return _("waits for round %(round)s to be scheduled") % {"round": min(rounds)}
    teams = {match.home_team_id, match.away_team_id} - {None}
    feeders = set(_feeder_codes(match))
    for other in unscheduled:
        if other.code in feeders or (
            other.sequence < match.sequence and teams & {other.home_team_id, other.away_team_id}
        ):
            return _("waits for match %(match)s to be scheduled") % {"match": other.code}
    return None
