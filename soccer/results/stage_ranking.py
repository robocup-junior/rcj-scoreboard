"""Final ranking of a stage, derived from its matches like standings; nothing is stored.

A knockout decides only the places it plays for: the final gives 1st and 2nd, the
third-place match 3rd and 4th, and the losers of one round share a block of places. Inside a
block the order is the previous stage's ranking, so a full ranking exists below the knockout.
A match whose code names no round (an imported or hand-made one) ranks its winner above its
loser; when it is the only one, it is the final.
Teams that cannot be separated on sporting criteria share a place;
``standings.forced_tiebreak_key`` only decides how such teams are listed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from itertools import groupby

from core.models import League, Stage, Team
from soccer.fixtures.resolve import winner_loser
from soccer.fixtures.rounds import FINAL, THIRD_PLACE, round_of
from soccer.models import (
    KNOCKOUT_SINGLE_ROUND,
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_SINGLE_ELIM,
    Match,
)
from soccer.results import standings
from soccer.stages.summary import fixture_summaries

# Where a team's prior rank came from; a lower tier outranks a higher one.
_FROM_SOURCE, _FROM_SEED, _UNKNOWN = 0, 1, 2

_FINAL_ORDER, _THIRD_ORDER, _LOSERS_ORDER, _UNNAMED_ORDER = 0, 1, 2, 3


@dataclass(frozen=True)
class PlaceRow:
    """One team's place; ``place`` is ``None`` while the team is still playing.

    ``shared`` marks a place several teams hold.
    """

    place: int | None
    team: Team
    how: str
    shared: bool = False
    #: An organizer set ``place`` by hand (place_overrides); ``computed_place`` is what it was.
    overridden: bool = False
    computed_place: int | None = None
    override_reason: str = ""


@dataclass(frozen=True)
class FinalRanking:
    rows: list[PlaceRow] = field(default_factory=list)
    #: Every match is closed out; ``False`` makes this a "ranking so far".
    complete: bool = False
    has_results: bool = False


class Rankings:
    """The tables and knockout rankings one request reads, each stage worked out once.

    Its rows are shared by every reader: copy a row (``dataclasses.replace``) to change it.
    """

    def __init__(self):
        self._tables: dict[int, standings.StageTables] = {}
        self._finals: dict[int, FinalRanking] = {}

    def tables(self, stage: Stage) -> standings.StageTables:
        if stage.pk not in self._tables:
            self._tables[stage.pk] = standings.compute_tables(stage)
        return self._tables[stage.pk]

    def final(self, stage: Stage, *, _seen: frozenset[int] = frozenset()) -> FinalRanking:
        if stage.pk not in self._finals:
            self._finals[stage.pk] = final_ranking(stage, self, _seen=_seen)
        return self._finals[stage.pk]


def stage_ranking(stage: Stage) -> list[PlaceRow]:
    """Ranked rows of any soccer stage: the final ranking of a knockout, else its standings."""
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return final_ranking(stage).rows
    return [
        PlaceRow(row.place, row.team, f"Rank {row.rank}", shared=row.shared)
        for row in standings.compute(stage)
    ]


def gameplay_places(league: League) -> dict[int, int]:
    """``{team_id: place}`` of the league's gameplay, from its last stage.

    The :func:`stage_ranking` of the last finished stage. Teams without a place (nothing
    finished yet) are left out and score no gameplay points."""
    # Completion is derived from the results (no stored status): every round generated and
    # every non-bye match closed (``soccer.stages.summary``).
    candidates = list(
        Stage.objects.filter(league=league, league_app=SOCCER_LEAGUE_APP).order_by("-order")
    )
    summaries = fixture_summaries(candidates, with_changes=False)
    for stage in candidates:
        if stage.pk in summaries and summaries[stage.pk].is_complete:
            return {row.team.pk: row.place for row in stage_ranking(stage) if row.place is not None}
    return {}


def overrides_for(tournament, key: str, value_key: str) -> dict[int, dict]:
    """``{team id: {value_key: Decimal, "reason": str}}`` of one kind of hand override
    of the award ranking."""
    out = {}
    for team_id, value in ((tournament.award_scoring or {}).get(key) or {}).items():
        try:
            out[int(team_id)] = {
                value_key: Decimal(str(value[value_key])),
                "reason": value["reason"],
            }
        except KeyError, ValueError, InvalidOperation, TypeError:
            continue
    return out


def gameplay_overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"points": Decimal, "reason": str}}``: gameplay points set by hand."""
    return overrides_for(tournament, "gameplay_overrides", "points")


def final_ranking(
    stage: Stage, rankings: Rankings | None = None, *, _seen: frozenset[int] = frozenset()
) -> FinalRanking:
    """The ranking of a single-elimination stage."""
    matches = list(
        stage.matches.filter(is_bye=False)
        .select_related("home_team", "away_team")
        .order_by("sequence", "id")
    )
    if not matches:
        return FinalRanking()
    entries = list(stage.entries.select_related("team"))
    source = _source_stage(stage, _seen)
    before = _source_places(source, stage, rankings or Rankings(), _seen | {stage.pk})
    prior = _PriorRanking(entries, source, before)

    config = getattr(stage, "soccer_config", None)
    one_round = getattr(config, "knockout_format", None) == KNOCKOUT_SINGLE_ROUND
    rounds = _rounds(matches, one_round)
    terminal = _terminal_matches(matches, rounds, one_round)
    playing: list[Team] = []
    blocks: dict[tuple, list[tuple[Team, str, str]]] = {}
    for team_id, (match, outcome) in terminal.items():
        team = match.home_team if match.home_team_id == team_id else match.away_team
        if outcome == "pending":
            playing.append(team)
            continue
        order, how = _block(match, rounds[match.pk], outcome, one_round)
        blocks.setdefault(order, []).append((team, how, outcome))

    rows = [PlaceRow(None, team, "Still playing") for team in sorted(playing, key=prior.sort_key)]
    counter = len(rows)
    for order in sorted(blocks):
        counter = _number_block(rows, blocks[order], counter, prior)
    unplayed = [(e.team, "Did not play", "decided") for e in entries if e.team_id not in terminal]
    counter = _number_block(rows, unplayed, counter, prior)
    rows.extend(_non_qualifiers(source, before, {e.team_id for e in entries}, counter))
    held = standings.shared_places(row.place for row in rows)
    return FinalRanking(
        rows=[replace(row, shared=row.place in held) for row in rows],
        complete=not any(m.status == Match.Status.SCHEDULED for m in matches),
        has_results=any(m.status in Match.REPORTED_STATUSES for m in matches),
    )


def _source_stage(stage, seen) -> Stage | None:
    """The stage whose ranking sets the order below the knockout; ``None`` if absent or cyclic."""
    config = getattr(stage, "soccer_config", None)
    source = getattr(config, "seed_source_stage", None)
    if source is None or source.pk == stage.pk or source.pk in seen:
        return None
    return source


def _source_places(source, stage, rankings, seen) -> list[PlaceRow]:
    """The source's teams in the order they are seeded into ``stage``, with their places in it.

    Where the groups of the source are cut one by one, that is the groups' firsts, then their
    seconds and so on. Teams share a place there when nothing separates two neighbours. A team
    without a group comes last.
    """
    if source is None:
        return []
    if source.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return rankings.final(source, _seen=seen).rows
    from soccer.services.auto_seed import source_ranking

    tables = rankings.tables(source)
    rows = source_ranking(source, stage, rankings)
    if rows is tables.overall:
        return [PlaceRow(r.place, r.team, "") for r in rows]
    group_of = {r.team.id: group for group, table in tables.by_group.items() for r in table}
    ungrouped = [r for r in tables.overall if r.team.id not in group_of]
    places: list[int] = []
    above = None
    for index, row in enumerate(rows, start=1):
        level = row.resolved_by_fallback or (
            row.group_fallback and above is not None and group_of[above] == group_of[row.team.id]
        )
        places.append(places[-1] if level else index)
        above = row.team.id
    places += range(len(rows) + 1, len(rows) + len(ungrouped) + 1)
    return [
        PlaceRow(place, row.team, "") for place, row in zip(places, rows + ungrouped, strict=True)
    ]


class _PriorRanking:
    """Each entrant's rank before the knockout: the source's place, else the entry seed."""

    def __init__(self, entries, source, before):
        # A team playing in the source again (a reopened match) has no place there.
        source_places = {r.team.id: r.place for r in before if r.place is not None}
        self._key = {}
        for entry in entries:
            if entry.team_id in source_places:
                self._key[entry.team_id] = (_FROM_SOURCE, source_places[entry.team_id])
            elif entry.seed is not None:
                self._key[entry.team_id] = (_FROM_SEED, entry.seed)
            else:
                self._key[entry.team_id] = (_UNKNOWN, 0)
        self.source_name = source.name if source else None

    def key(self, team):
        """Equal keys cannot be told apart, so those teams share a place."""
        return self._key.get(team.id, (_UNKNOWN, 0))

    def sort_key(self, team):
        return (self.key(team), standings.forced_tiebreak_key(team))

    def reason(self, team):
        tier, value = self.key(team)
        if tier == _FROM_SOURCE:
            return f"ranked by {self.source_name} position {value}"
        if tier == _FROM_SEED:
            return f"ranked by seed {value}"
        return None


def _rounds(matches, one_round):
    """``{match id: round}`` (``round_of``); ``None`` where the code names no round.

    The only such match is the final, unless the stage has other rounds or stops before one.
    """
    rounds = {m.pk: round_of(m.code.partition(":")[2]) for m in matches}
    unnamed = [m for m in matches if rounds[m.pk] is None and m.status != Match.Status.CANCELLED]
    if len(unnamed) == 1 and not one_round and set(rounds.values()) <= {None, THIRD_PLACE}:
        rounds[unnamed[0].pk] = FINAL
    return rounds


def _terminal_matches(matches, rounds, one_round):
    """``{team_id: (match, outcome)}`` for each team's last match, furthest into the bracket."""
    last: dict[int, tuple[tuple, Match]] = {}
    for match in matches:
        # A match of no known round comes before every known one.
        played = rounds[match.pk]
        depth = (-(played.teams if played else math.inf), match.sequence)
        for team_id in (match.home_team_id, match.away_team_id):
            if team_id is not None and (team_id not in last or depth > last[team_id][0]):
                last[team_id] = (depth, match)
    return {
        team_id: (match, _outcome(match, rounds[match.pk], team_id, one_round))
        for team_id, (_d, match) in last.items()
    }


def _outcome(match, played, team_id, one_round):
    """``pending``, ``won``, ``lost`` or ``undecided`` (no winner: cancelled, or a tie).

    A stage that plays one round carries nobody on, so its winners are "won", not "undecided".
    """
    if match.status == Match.Status.SCHEDULED:
        return "pending"
    winner, _loser = winner_loser(match)
    if winner is None:
        return "undecided"
    if winner.id == team_id and not one_round and played not in (FINAL, THIRD_PLACE, None):
        # Won a round but the bracket never carried the team on.
        return "undecided"
    return "won" if winner.id == team_id else "lost"


def _block(match, played, outcome, one_round):
    """``(sort order, how)`` of the block of places a team's last match decides."""
    name = played.in_words if played else f"match {match.number}"
    if one_round and outcome == "won":
        # A one-round stage: the winners are the first block, above every loser.
        return (_FINAL_ORDER, 0), f"Won {name}"
    if played in (FINAL, THIRD_PLACE, None):
        base = {FINAL: _FINAL_ORDER, THIRD_PLACE: _THIRD_ORDER, None: _UNNAMED_ORDER}[played]
        verb = {"won": "Won", "lost": "Lost"}.get(outcome)
        return (base, 0 if outcome == "won" else 1 if outcome == "lost" else 2), (
            f"{verb} {name}" if verb else f"Played {name}"
        )
    return (_LOSERS_ORDER, played.teams), (
        f"Lost in {name}" if outcome == "lost" else f"Played in {name}"
    )


def _number_block(rows, members, counter, prior):
    """Append ``members`` ``(team, how, outcome)`` in prior order; ties share a place."""
    members = sorted(members, key=lambda m: prior.sort_key(m[0]))
    for _key, tied in groupby(members, key=lambda m: prior.key(m[0])):
        tied = list(tied)
        for team, how, outcome in tied:
            reason = prior.reason(team) if len(members) > 1 else None
            if outcome == "undecided":
                how += " · no winner recorded"
            rows.append(
                PlaceRow(
                    counter + 1,
                    team,
                    f"{how} · {reason}" if reason else how,
                )
            )
        counter += len(tied)
    return counter


def _non_qualifiers(source, before, entry_ids, counter):
    """Source-ranked teams that never entered the knockout, below it and in source order."""
    rows: list[PlaceRow] = []
    previous = None
    place = counter
    for row in before:
        if row.team.id in entry_ids:
            continue
        if not rows or row.place != previous:
            place = counter + len(rows) + 1
        previous = row.place
        rows.append(
            PlaceRow(
                place,
                row.team,
                f"Did not qualify · {source.name} position {row.place}",
            )
        )
    return rows
