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

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import StageRound
from soccer.fixtures.common import FixtureGenerationError
from soccer.models import Match, MatchReferee
from soccer.models.match import match_code
from soccer.referees.assignments import unassign_conflicted_referees

#: What the host reads when the preview they confirm is not the current one (stale or missing).
OUTDATED_PREVIEW = "This preview is outdated, please review again."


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
class PlannedRow:
    """A pairing-pending row planned ahead (#378) that committing fills or deletes.

    A filled row keeps its time, table and referees; ``note`` says what they are
    (``"Sat 10:20, Table A, 1 referee"``, empty when none is set yet).
    """

    pk: int
    code: str
    label: str
    planned_as: tuple[str, str]
    note: str = ""

    @property
    def described(self) -> str:
        return f"{self.label} ({self.note})" if self.note else self.label


def describe_planned(match, tz) -> str:
    """Time, table and referee count of a planned row, for the preview and the flash."""
    bits = []
    if match.scheduled_start is not None:
        bits.append(timezone.localtime(match.scheduled_start, tz).strftime("%a %H:%M %Z"))
    if match.field_id:
        bits.append(match.field.name)
    if referees := MatchReferee.objects.filter(match=match).count():
        bits.append(f"{referees} referee{'s' if referees != 1 else ''}")
    return ", ".join(bits)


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
    # The planned row (pk) this match fills instead of creating a new row; None when new.
    fills: int | None = None
    # Single-elim: the label the match is planned under (``QF1``), for the host's notes.
    label: str = ""
    # Swiss: the sides ("home", "away") whose team was set by hand before the round was
    # paired and is kept (``plan_swiss_round(keep_hand_set=True)``).
    hand_set: tuple[str, ...] = ()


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
    written_round: object = None  # the StageRound ``write_matches`` created or filled, if any
    # Planned rows the commit fills (by ``ProposedMatch.fills``), and those it deletes.
    planned: dict[int, PlannedRow] = field(default_factory=dict)
    dropped: list[PlannedRow] = field(default_factory=list)
    # Automatic Swiss pairing (nobody previews it): rows it does not need are kept, cancelled,
    # and referees stay on the rows it fills.
    keep_planned: bool = False
    kept: list[PlannedRow] = field(default_factory=list)
    # Swiss: later rounds the commit plans ahead as pairing-pending rows (round 1 only).
    later_rounds: int = 0
    # Swiss: (row pk, home team id, away team id) of the round's rows that hold a team set by
    # hand, kept or not. Part of the fingerprint: Generate must not overwrite or keep teams
    # that were set after the preview was shown.
    set_by_hand: list[tuple] = field(default_factory=list)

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
        """Display rows: code, section, readable sides, bye flag, what a filled row keeps.

        ``home_by_hand`` / ``away_by_hand``: the side holds a team set by hand into this match.
        The mark follows the team when the pair is turned around and goes when a swap in the
        preview moves the team to another match.
        """
        planned_team = {seat.key: seat.team.pk for seat in self.seats if seat.team}
        by_hand = {
            m.code: {planned_team[getattr(m, f"{side}_seat")] for side in m.hand_set}
            for m in self.matches
            if m.hand_set
        }
        return [
            {
                "hand_set": m.code in by_hand,
                "home_by_hand": self._team_id(m.home_seat) in by_hand.get(m.code, ()),
                "away_by_hand": self._team_id(m.away_seat) in by_hand.get(m.code, ()),
                "keeps": self.planned[m.fills].note if m.fills in self.planned else "",
                "fills": m.fills is not None,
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

    @property
    def fills_count(self) -> int:
        return sum(1 for m in self.matches if m.fills is not None)

    @property
    def hand_set_count(self) -> int:
        return sum(1 for m in self.matches if m.hand_set)

    @property
    def dropped_notes(self) -> list[str]:
        return [row.described for row in self.dropped]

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
            # Which planned rows the commit fills and deletes: rows that appeared, went or
            # changed since the preview make it stale. Their times and referees may change.
            "fills": [(m.code, m.fills) for m in self.matches if m.fills is not None],
            "hand_set": [(m.code, m.hand_set) for m in self.matches if m.hand_set],
            "set_by_hand": self.set_by_hand,
            "dropped": sorted(row.pk for row in self.dropped),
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


def require_fingerprint(fingerprint: str | None) -> str:
    """The fingerprint a confirm POST must carry; a missing one is as outdated as a stale one."""
    if not fingerprint:
        raise StaleProposal(f"{OUTDATED_PREVIEW} Nothing was generated.")
    return fingerprint


def check_fingerprint(proposal: FixtureProposal, fingerprint: str | None) -> None:
    """Refuse a proposal whose inputs changed since it was shown. ``None`` skips the check.

    The views never pass ``None`` (``require_fingerprint``); service callers that commit
    "whatever the stage plans now" (Advance, tests) do.
    """
    if fingerprint and fingerprint != proposal.fingerprint():
        raise StaleProposal(
            f"{OUTDATED_PREVIEW} The stage changed since this preview was shown (teams, "
            "results or fixtures); nothing was generated."
        )


class GeneratedBracket(list):
    """The matches ``write_matches`` wrote, plus what filling planned rows changed (#378).

    ``deleted``: planned rows the teams no longer needed, e.g. ``"QF3 (Sat 10:20, 1 referee)"``;
    ``changed``: rows whose pairing is not what was planned, e.g.
    ``"QF1 is now Team D vs Team E (was Seed 1 vs Seed 8)"``; ``needs_slot``: pairings that
    found no planned row left (new rows without a time); ``unassigned``: referees taken off a
    planned row for a conflict of interest with a team just placed there.
    """

    def __init__(self, matches=()):
        super().__init__(matches)
        self.deleted: list[str] = []
        self.changed: list[str] = []
        self.needs_slot = 0
        self.unassigned = 0
        self.kept: list[str] = []

    def notes(self) -> str:
        """A sentence for the host's flash; empty when the plan was kept as it was."""
        parts = []
        if self.deleted:
            parts.append("Planned matches deleted: " + "; ".join(self.deleted) + ".")
        if self.changed:
            parts.append("Planned matches that changed: " + "; ".join(self.changed) + ".")
        return " ".join(parts)


def _pairing_text(match, placeholders) -> str:
    home = match.home_team.name if match.home_team_id else placeholders[0]
    away = match.away_team.name if match.away_team_id else placeholders[1]
    return f"{home} vs {away}"


def write_matches(stage, proposal: FixtureProposal) -> GeneratedBracket:
    """Create the proposal's matches (and the Swiss round row). Caller holds the locks.

    A match that ``fills`` a planned row (#378) is written into that row, which keeps its
    time, table and referees; planned rows the proposal drops are deleted one by one (one
    audit entry each). Everything else is created.
    """
    stage_round = None
    if proposal.round_index is not None:
        stage_round = (
            StageRound.objects.select_for_update()
            .filter(stage=stage, index=proposal.round_index)
            .first()
        )
        if stage_round is None:
            stage_round = StageRound.objects.create(
                stage=stage, index=proposal.round_index, paired_at=timezone.now()
            )
    result = GeneratedBracket()
    locked = {}
    if proposal.planned or proposal.dropped or proposal.kept:
        # The tournament lock is held; take the stage's match rows in pk order, the order
        # every schedule writer uses.
        locked = {
            m.pk: m
            for m in Match.objects.select_for_update(of=("self",))
            .filter(stage=stage)
            .select_related("field")
            .order_by("pk")
        }
    # One at a time, so each deletion is its own audit entry.
    for row in proposal.dropped:
        if row.pk in locked:
            locked.pop(row.pk).delete()
            result.deleted.append(row.described)
    for row in proposal.kept:
        # Not deleted: it keeps its time, table and referees, and no longer waits for teams.
        if row.pk in locked:
            kept = locked.pop(row.pk)
            kept.status = Match.Status.CANCELLED
            kept.save(update_fields=["status"])
            result.kept.append(row.described)
    seats = {seat.key: seat for seat in proposal.seats}
    new_rows = []
    for m in proposal.matches:
        home = proposal.team_at(m.home_seat) if m.home_seat else None
        away = proposal.team_at(m.away_seat) if m.away_seat else None
        match = locked.get(m.fills) if m.fills is not None else None
        is_new = match is None
        if match is None:
            if proposal.planned and not m.is_bye and stage_round is not None:
                result.needs_slot += 1
            match = Match(
                stage=stage,
                stage_round=stage_round if m.in_round else None,
                group=m.group,
                sequence=m.sequence,
                code=m.code,
                is_bye=m.is_bye,
            )
        else:
            planned_as = proposal.planned[m.fills].planned_as
            now_as = planned_as
            if proposal.kind == "single_elim":
                now_as = tuple(
                    placeholder or f"Seed {seats[seat].seed}"
                    for placeholder, seat in (
                        (m.home_placeholder, m.home_seat),
                        (m.away_placeholder, m.away_seat),
                    )
                )
            if now_as != planned_as:
                result.changed.append(
                    f"{m.label} is now {_pairing_text(match, now_as)} "
                    f"(was {planned_as[0]} vs {planned_as[1]})"
                )
            # A referee on a planned row may have a conflict against a team just placed there
            # (not against a team set there by hand earlier: that one was confirmed then).
            team_ids = {t.pk for t in (home, away) if t} - {match.home_team_id, match.away_team_id}
            if not proposal.keep_planned:
                result.unassigned += len(unassign_conflicted_referees(match, team_ids))
        match.home_team, match.away_team = home, away
        match.home_placeholder = m.home_placeholder
        match.away_placeholder = m.away_placeholder
        try:
            match.save()
        except ValidationError as exc:
            # A code a Rescue run kept after a league rename refuses here; show it, not a 500.
            raise FixtureGenerationError(exc.messages) from exc
        result.append(match)
        if is_new:
            new_rows.append(match)
    if new_rows:
        # A match that joins a round whose other matches are all published asks the host
        # "Publish this one too?" (V2); it stays internal until answered.
        from soccer.publish.matches import flag_added_matches

        flag_added_matches(stage, new_rows)
    proposal.written_round = stage_round
    return result


__all__ = [
    "FixtureProposal",
    "GeneratedBracket",
    "PlannedRow",
    "ProposedMatch",
    "RosterRow",
    "Seat",
    "StaleProposal",
    "check_fingerprint",
    "describe_planned",
    "load_roster",
    "match_code",
    "require_fingerprint",
    "write_matches",
]
