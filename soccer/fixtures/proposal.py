"""A fixture proposal: what generating a stage (or a Swiss round) would create (#375).

Planners are pure reads: they build a ``FixtureProposal`` from the stage's active roster and
write nothing. A proposal is a set of **seats** plus matches that refer to seat keys, so a
swap of two teams between seats always leaves a valid structure (round-robin still plays
every pair, a bracket swaps positions, Swiss exchanges partners). ``write_matches`` is the
one place matches are created; the locked commit re-plans, compares fingerprints and writes.
"""

import hashlib
import json
from dataclasses import dataclass, field

from core.models import StageRound
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import Match
from soccer.models.match import match_code


class StaleProposal(FixtureGenerationError):
    """The stage changed since the proposal was shown; nothing was written."""


@dataclass(frozen=True)
class RosterRow:
    """One team taking part: its entry's group and seed. ``entry_id`` is None until entered."""

    team: object
    group: int | None
    seed: int | None
    entry_id: int | None = None


@dataclass(frozen=True)
class Seat:
    """A position in the structure; ``team`` is who sits there by default."""

    key: str
    team: object
    group: int | None = None
    seed: int | None = None


@dataclass(frozen=True)
class ProposedMatch:
    sequence: int
    code: str
    section: str
    home_seat: str | None
    away_seat: str | None
    group: int | None = None
    home_placeholder: str = ""
    away_placeholder: str = ""
    is_bye: bool = False
    # Swiss only: the round row this match belongs to (the proposal's ``round_index``).
    in_round: bool = False


@dataclass
class FixtureProposal:
    stage: object
    kind: str
    seats: list[Seat]
    matches: list[ProposedMatch]
    roster: list[RosterRow]
    round_index: int | None = None
    # Seat key -> team, as planned. Hand edits replace entries of this mapping.
    assignment: dict[str, object] = field(default_factory=dict)
    written_round: object = None  # the StageRound ``write_matches`` created, if any

    def __post_init__(self):
        if not self.assignment:
            self.assignment = {seat.key: seat.team for seat in self.seats}

    def team_at(self, key):
        return self.assignment.get(key)

    def _team_id(self, seat_key):
        team = self.team_at(seat_key) if seat_key else None
        return team.pk if team else None

    def side_label(self, seat_key, placeholder):
        from soccer.fixtures.labels import humanize_placeholder

        team = self.team_at(seat_key) if seat_key else None
        return team.name if team else humanize_placeholder(placeholder)

    @property
    def match_count(self) -> int:
        return len(self.matches)

    @property
    def round_count(self) -> int | None:
        sections = {m.section for m in self.matches}
        return len(sections) or None

    def rows(self) -> list[dict]:
        """Display rows: code, section, readable sides, bye flag."""
        return [
            {
                "code": m.code,
                "section": m.section,
                "group": m.group,
                "home": self.side_label(m.home_seat, m.home_placeholder),
                "away": "bye" if m.is_bye else self.side_label(m.away_seat, m.away_placeholder),
                "is_bye": m.is_bye,
                "home_seat": m.home_seat,
                "away_seat": m.away_seat,
                "home_id": self._team_id(m.home_seat),
                "away_id": self._team_id(m.away_seat),
            }
            for m in self.matches
        ]

    def fingerprint(self) -> str:
        """Hash of the stage, kind, round, roster and the planned (unedited) pairings."""
        payload = {
            "stage": self.stage.pk,
            "kind": self.kind,
            "round": self.round_index,
            "roster": sorted((r.team.pk, r.group, r.seed) for r in self.roster),
            "seats": [(s.key, s.team.pk if s.team else None) for s in self.seats],
            "matches": [
                (m.sequence, m.code, m.home_seat, m.away_seat, m.home_placeholder, m.is_bye)
                for m in self.matches
            ],
        }
        blob = json.dumps(payload, sort_keys=True, default=str).encode()
        return hashlib.sha256(blob).hexdigest()[:24]


def load_roster(stage, *, for_update=False) -> list[RosterRow]:
    """Active entries by group, then seed (nulls last), then id.

    ``for_update`` row-locks the entries only (not their teams).
    """
    from soccer.fixtures.common import active_entries_by_seed

    entries = active_entries_by_seed(stage, group_first=True).select_related("team")
    if for_update:
        entries = entries.select_for_update(of=("self",))
    return [RosterRow(team=e.team, group=e.group, seed=e.seed, entry_id=e.pk) for e in entries]


def check_fingerprint(proposal: FixtureProposal, fingerprint: str | None) -> None:
    """Refuse a proposal whose inputs changed since it was shown. ``None`` skips the check."""
    if fingerprint and fingerprint != proposal.fingerprint():
        raise StaleProposal(
            "The stage changed since this preview was shown (teams, results or fixtures). "
            "Review the new preview and confirm again; nothing was generated."
        )


def write_matches(stage, proposal: FixtureProposal) -> list[Match]:
    """Create the proposal's matches (and the Swiss round row). Caller holds the locks."""
    stage_round = None
    if proposal.round_index is not None:
        stage_round = StageRound.objects.create(stage=stage, index=proposal.round_index)
    created = []
    for m in proposal.matches:
        created.append(
            Match.objects.create(
                stage=stage,
                stage_round=stage_round if m.in_round else None,
                group=m.group,
                sequence=m.sequence,
                code=m.code,
                home_team=proposal.team_at(m.home_seat) if m.home_seat else None,
                away_team=proposal.team_at(m.away_seat) if m.away_seat else None,
                home_placeholder=m.home_placeholder,
                away_placeholder=m.away_placeholder,
                is_bye=m.is_bye,
            )
        )
    proposal.written_round = stage_round
    return created


__all__ = [
    "FixtureProposal",
    "ProposedMatch",
    "RosterRow",
    "Seat",
    "StaleProposal",
    "check_fingerprint",
    "load_roster",
    "match_code",
    "write_matches",
]
