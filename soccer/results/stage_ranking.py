"""Final ranking of a stage (#373), derived from its matches like standings; nothing is stored.

A knockout decides only the places it plays for: the final gives 1st and 2nd, the
third-place match 3rd and 4th, and the losers of one round share a block of places. Inside a
block the order is the previous stage's ranking, so a full ranking exists below the knockout.
Teams that cannot be separated on sporting criteria share a place (#432);
``standings.forced_tiebreak_key`` only decides how such teams are listed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import groupby

from django.utils.translation import gettext as _

from core.models import Stage, Team
from soccer.fixtures.resolve import winner_loser
from soccer.fixtures.single_elim import round_bucket
from soccer.models import KNOCKOUT_SINGLE_ROUND, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.results import standings

# Where a team's prior rank came from; a lower tier outranks a higher one.
_FROM_SOURCE, _FROM_SEED, _UNKNOWN = 0, 1, 2

_FINAL_ORDER, _THIRD_ORDER, _LOSERS_ORDER = 0, 1, 2


@dataclass(frozen=True)
class PlaceRow:
    """One team's place; ``place`` is ``None`` while the team is still playing.

    ``shared`` marks a place several teams hold (#432). ``decided_by_match`` is ``False``
    when the team's match produced no winner (cancelled), so only the previous ranking
    ordered it.
    """

    place: int | None
    team: Team
    how: str
    prior_rank: int | None = None
    decided_by_match: bool = True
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


def stage_ranking(stage: Stage, *, _seen: frozenset[int] = frozenset()) -> list[PlaceRow]:
    """Ranked rows of any soccer stage: the final ranking of a knockout, else its standings."""
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return final_ranking(stage, _seen=_seen).rows
    return [
        PlaceRow(row.place, row.team, _("Rank %(rank)s") % {"rank": row.rank}, shared=row.shared)
        for row in standings.compute(stage)
    ]


def final_ranking(stage: Stage, *, _seen: frozenset[int] = frozenset()) -> FinalRanking:
    """The D-KO-2 ranking of a single-elimination stage."""
    matches = list(
        stage.matches.filter(is_bye=False)
        .select_related("home_team", "away_team")
        .order_by("sequence", "id")
    )
    if not matches:
        return FinalRanking()
    entries = list(stage.entries.select_related("team"))
    source = _source_stage(stage, _seen)
    prior = _PriorRanking(entries, source, _seen | {stage.pk})

    config = getattr(stage, "soccer_config", None)
    one_round = getattr(config, "knockout_format", None) == KNOCKOUT_SINGLE_ROUND
    terminal = _terminal_matches(matches, one_round)
    playing: list[Team] = []
    blocks: dict[tuple, list[tuple[Team, str, str]]] = {}
    for team_id, (match, outcome) in terminal.items():
        team = match.home_team if match.home_team_id == team_id else match.away_team
        if outcome == "pending":
            playing.append(team)
            continue
        order, how = _block(match, outcome, one_round)
        blocks.setdefault(order, []).append((team, how, outcome))

    rows = [
        PlaceRow(None, team, _("Still playing"), prior.display(team))
        for team in sorted(playing, key=prior.sort_key)
    ]
    counter = len(rows)
    for order in sorted(blocks):
        counter = _number_block(rows, blocks[order], counter, prior)
    did_not_play = _("Did not play")
    unplayed = [(e.team, did_not_play, "decided") for e in entries if e.team_id not in terminal]
    counter = _number_block(rows, unplayed, counter, prior)
    rows.extend(_non_qualifiers(source, {e.team_id for e in entries}, counter))
    return FinalRanking(
        rows=rows,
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


class _PriorRanking:
    """Each entrant's rank before the knockout: the source's place, else the entry seed."""

    def __init__(self, entries, source, seen):
        source_places = (
            {r.team.id: r.place for r in stage_ranking(source, _seen=seen)} if source else {}
        )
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

    def display(self, team):
        tier, value = self.key(team)
        return None if tier == _UNKNOWN else value

    def sort_key(self, team):
        return (self.key(team), standings.forced_tiebreak_key(team))

    def reason(self, team):
        tier, value = self.key(team)
        if tier == _FROM_SOURCE:
            return _("ranked by %(stage)s position %(place)s") % {
                "stage": self.source_name,
                "place": value,
            }
        if tier == _FROM_SEED:
            return _("ranked by seed %(seed)s") % {"seed": value}
        return None


def _terminal_matches(matches, one_round=False):
    """``{team_id: (match, outcome)}`` for each team's last match, furthest into the bracket."""
    last: dict[int, tuple[tuple, Match]] = {}
    for match in matches:
        depth = (-_round_size(match.code), match.sequence)
        for team_id in (match.home_team_id, match.away_team_id):
            if team_id is not None and (team_id not in last or depth > last[team_id][0]):
                last[team_id] = (depth, match)
    return {
        team_id: (match, _outcome(match, team_id, one_round))
        for team_id, (_d, match) in last.items()
    }


def _outcome(match, team_id, one_round=False):
    """``pending``, ``won``, ``lost`` or ``undecided`` (no winner: cancelled, or a tie).

    A stage that plays one round carries nobody on, so its winners are "won", not "undecided".
    """
    if match.status == Match.Status.SCHEDULED:
        return "pending"
    winner, _loser = winner_loser(match)
    if winner is None:
        return "undecided"
    if winner.id == team_id and not one_round and _bucket(match.code) not in ("F", "3RD"):
        # Won a round but the bracket never carried the team on.
        return "undecided"
    return "won" if winner.id == team_id else "lost"


def _bucket(code):
    return round_bucket(code.partition(":")[2])


_ROUND_OF_RE = re.compile(r"^R(\d+)$")


def _round_size(code):
    """Teams a round starts with (``F`` 2, ``SF`` 4, ``R16`` 16); the play-off counts as 3."""
    bucket = _bucket(code)
    if size := {"F": 2, "3RD": 2, "PO": 3, "SF": 4, "QF": 8}.get(bucket):
        return size
    if match := _ROUND_OF_RE.match(bucket):
        return int(match.group(1))
    return 10_000


def _round_name(code):
    bucket = _bucket(code)
    names = {
        "F": _("the final"),
        "3RD": _("the third-place match"),
        "PO": _("the play-off"),
        "SF": _("the semi-finals"),
        "QF": _("the quarter-finals"),
    }
    if bucket in names:
        return names[bucket]
    if match := _ROUND_OF_RE.match(bucket):
        return _("the round of %(teams)s") % {"teams": match.group(1)}
    return bucket or _("knockout")


def _block(match, outcome, one_round=False):
    """``(sort order, how)`` of the block of places a team's last match decides."""
    bucket = _bucket(match.code)
    name = {"round": _round_name(match.code)}
    if one_round and outcome == "won":
        # A one-round stage: the winners are the first block, above every loser.
        return (_FINAL_ORDER, 0), _("Won %(round)s") % name
    if bucket in ("F", "3RD"):
        base = _FINAL_ORDER if bucket == "F" else _THIRD_ORDER
        if outcome == "won":
            return (base, 0), _("Won %(round)s") % name
        if outcome == "lost":
            return (base, 1), _("Lost %(round)s") % name
        return (base, 2), _("Played %(round)s") % name
    how = _("Lost in %(round)s") if outcome == "lost" else _("Played in %(round)s")
    return (_LOSERS_ORDER, _round_size(match.code)), how % name


def _number_block(rows, members, counter, prior):
    """Append ``members`` ``(team, how, outcome)`` in prior order; ties share a place."""
    members = sorted(members, key=lambda m: prior.sort_key(m[0]))
    for _key, tied in groupby(members, key=lambda m: prior.key(m[0])):
        tied = list(tied)
        for team, how, outcome in tied:
            reason = prior.reason(team) if len(members) > 1 else None
            if outcome == "undecided":
                how += " · " + _("no winner recorded")
            rows.append(
                PlaceRow(
                    counter + 1,
                    team,
                    f"{how} · {reason}" if reason else how,
                    prior.display(team),
                    decided_by_match=outcome != "undecided",
                    shared=len(tied) > 1,
                )
            )
        counter += len(tied)
    return counter


def _non_qualifiers(source, entry_ids, counter):
    """Source-ranked teams that never entered the knockout, below it and in source order."""
    if source is None:
        return []
    rows: list[PlaceRow] = []
    previous = None
    place = counter
    for row in stage_ranking(source):
        if row.team.id in entry_ids:
            continue
        if row.place != previous:
            place = counter + len(rows) + 1
        previous = row.place
        rows.append(
            PlaceRow(
                place,
                row.team,
                _("Did not qualify · %(stage)s position %(place)s")
                % {"stage": source.name, "place": row.place},
                row.place,
                shared=row.shared,
            )
        )
    return rows


def gameplay_places(league) -> dict[int, int]:
    """``{team_id: place}`` of the league's gameplay, from its last finished stage."""
    from core.models import Stage
    from core.stage_summary import fixture_summaries
    from soccer.models import SOCCER_LEAGUE_APP

    candidates = list(
        Stage.objects.filter(league=league, league_app=SOCCER_LEAGUE_APP).order_by("-order")
    )
    summaries = fixture_summaries(candidates, with_changes=False)
    stages = [
        stage for stage in candidates if stage.pk in summaries and summaries[stage.pk].is_complete
    ][:1]
    if not stages:
        return {}
    return {row.team.pk: row.place for row in stage_ranking(stages[0]) if row.place is not None}
