"""Single-elim (seeded bracket) fixture generator."""

import logging
import zoneinfo
from typing import NamedTuple

from django.db import transaction
from django.db.models import Q

from soccer.fixtures.common import (
    FixtureGenerationError,
    actor_context,
    assert_no_existing_matches,
    lock_stage,
)
from soccer.fixtures.edits import commit_review, review
from soccer.fixtures.proposal import (
    FixtureProposal,
    PlannedRow,
    ProposedMatch,
    Seat,
    describe_planned,
    load_roster,
)
from soccer.models import (
    FINAL_THIRD_SIZE,
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    PAGE_PLAYOFF_SIZES,
    SINGLE_ROUND_SIZES,
    STAGE_TYPE_SINGLE_ELIM,
    SUPPORTED_SE_BRACKET_SIZES,
    Match,
)

logger = logging.getLogger(__name__)

# The se_bracket_size values each knockout format may store.
_SIZES_BY_FORMAT = {
    KNOCKOUT_BRACKET: SUPPORTED_SE_BRACKET_SIZES,
    KNOCKOUT_PAGE_PLAYOFF: PAGE_PLAYOFF_SIZES,
    KNOCKOUT_FINAL_THIRD: (FINAL_THIRD_SIZE,),
    KNOCKOUT_SINGLE_ROUND: SINGLE_ROUND_SIZES,
}

# Placeholder prefixes; ``resolve`` matches dependents on these.
WINNER_PREFIX = "Winner of "
RUNNERUP_PREFIX = "Runner-up of "


def round_bucket(label: str) -> str:
    """Round kind of an SE match label: ``QF3 -> QF``, ``R16:3 -> R16``, ``F -> F``."""
    if label.startswith(("QF", "SF")):
        return label[:2]
    if label.startswith("R") and ":" in label:
        return label.split(":", 1)[0]
    return label


def bracket_round_count(labels) -> int:
    """Rounds in a bracket from its match labels; the third-place match shares the final's."""
    return len({round_bucket(label) for label in labels if label != "3RD"})


_SECTION_NAMES = {
    "F": "Final",
    "SF": "Semi-finals",
    "QF": "Quarter-finals",
    "3RD": "Third place",
    "PO": "Play-off",
}


def _section(label: str) -> str:
    bucket = round_bucket(label)
    if bucket in _SECTION_NAMES:
        return _SECTION_NAMES[bucket]
    return f"Round of {bucket[1:]}" if bucket.startswith("R") else bucket


def is_planned_row(match) -> bool:
    """A bracket row planned ahead: not played, no team in it, not a bye (#378)."""
    return (
        match.status == Match.Status.SCHEDULED
        and not match.is_bye
        and match.home_team_id is None
        and match.away_team_id is None
    )


#: What a seat of a bracket planned ahead reads until Generate seeds it ("Seed 4").
SEED_PREFIX = "Seed "


def _seed_label(seed) -> str:
    return f"{SEED_PREFIX}{seed}"


def seated_by_hand(match) -> list[str]:
    """The sides of ``match`` that hold a team although the seat still waits for its seed.

    Generate clears "Seed N" when it seeds a bracket planned ahead, so such a team was put
    there some other way, and it keeps Generate from filling the bracket.
    """
    return [
        side
        for side in ("home", "away")
        if getattr(match, f"{side}_team_id") is not None
        and getattr(match, f"{side}_placeholder").startswith(SEED_PREFIX)
    ]


def waits_for_seeds(stage) -> bool:
    """The bracket was planned ahead and Generate has not seeded it yet."""
    return Match.objects.filter(
        Q(home_placeholder__startswith=SEED_PREFIX) | Q(away_placeholder__startswith=SEED_PREFIX),
        stage=stage,
    ).exists()


def planned_rows(stage) -> list:
    """The stage's rows when all of them are a bracket planned ahead, else ``[]`` (#378)."""
    rows = list(Match.objects.filter(stage=stage).select_related("field").order_by("pk"))
    return rows if rows and all(is_planned_row(m) for m in rows) else []


def propose_single_elim(stage, config, roster=None) -> FixtureProposal:
    """The bracket ``stage`` would generate, without writing anything.

    One seat per bracket seed 1..t (the roster in seed order); byes are simply seats that
    skip round one. When the bracket was planned ahead (``plan_single_elim``) each match
    that has a planned row fills it by label, and the rows no longer needed are dropped.
    """
    if roster is None:
        roster = load_roster(stage)
    roster = sorted(roster, key=lambda r: (r.seed is None, r.seed or 0, r.entry_id or 0))
    bracket_size = config.se_bracket_size
    supported = _SIZES_BY_FORMAT.get(config.knockout_format, ())
    if bracket_size not in supported:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has se_bracket_size={bracket_size}, "
            f"not in {sorted(supported)} for knockout_format={config.knockout_format!r}."
        )
    t = len(roster)
    if t == 0:
        raise FixtureGenerationError("Stage has no active StageEntry rows; add participants first.")
    if t == 1:
        raise FixtureGenerationError(
            "Single-elim stage needs at least 2 teams; a 1-team bracket is degenerate."
        )
    too_few = team_count_problem(config.knockout_format, t, bracket_size)
    if too_few:
        raise FixtureGenerationError(too_few)
    if t > bracket_size:
        raise FixtureGenerationError(
            f"Stage has {t} teams but bracket size is {bracket_size}; "
            f"widen se_bracket_size or withdraw teams before generating."
        )
    code_prefix = f"{stage.league.abbrev}#{stage.order}:"
    specs = plan_knockout(
        config.knockout_format,
        t=t,
        bracket_size=bracket_size,
        has_bronze=config.third_place_match,
        code_prefix=code_prefix,
    )
    existing = planned_rows(stage)
    by_code = {m.code: m for m in existing}
    tz = zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    next_seq = max((m.sequence for m in existing), default=0) + 1
    seats = [Seat(key=f"s{i}", team=row.team, seed=i) for i, row in enumerate(roster, start=1)]
    matches, planned, wanted = [], {}, set()
    for spec in specs:
        code = f"{code_prefix}{spec.label}"
        wanted.add(code)
        row = by_code.get(code)
        sequence = spec.sequence
        if existing:
            sequence = row.sequence if row is not None else next_seq
            next_seq += row is None
        if row is not None:
            planned[row.pk] = PlannedRow(
                pk=row.pk,
                code=code,
                label=spec.label,
                planned_as=(row.home_placeholder, row.away_placeholder),
                note=describe_planned(row, tz),
            )
        matches.append(
            ProposedMatch(
                sequence=sequence,
                code=code,
                section=_section(spec.label),
                home_seat=f"s{spec.home_seed}" if spec.home_seed else None,
                away_seat=f"s{spec.away_seed}" if spec.away_seed else None,
                home_placeholder=spec.home_placeholder,
                away_placeholder=spec.away_placeholder,
                fills=row.pk if row is not None else None,
                label=spec.label,
            )
        )
    dropped = [
        PlannedRow(
            pk=m.pk,
            code=m.code,
            label=m.code.removeprefix(code_prefix),
            planned_as=(m.home_placeholder, m.away_placeholder),
            note=describe_planned(m, tz),
        )
        for m in existing
        if m.code not in wanted
    ]
    return FixtureProposal(
        stage=stage,
        kind=STAGE_TYPE_SINGLE_ELIM,
        seats=seats,
        matches=matches,
        roster=list(roster),
        planned=planned,
        dropped=dropped,
    )


def plan_single_elim(stage, *, actor=None):
    """Create the whole bracket of ``se_bracket_size`` as pairing-pending rows (no teams yet).

    Times, tables and referees can be set on them before the stage's teams are known;
    ``generate_single_elim`` later fills the seeds in by label.
    """
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(
            stage,
            STAGE_TYPE_SINGLE_ELIM,
            supported=(*SUPPORTED_SE_BRACKET_SIZES, *PAGE_PLAYOFF_SIZES),
            lock_parents=("league",),
        )
        assert_no_existing_matches(stage)
        size = config.se_bracket_size
        if size not in _SIZES_BY_FORMAT.get(config.knockout_format, ()):
            raise FixtureGenerationError(
                f"SoccerStageConfig for stage {stage.name!r} has se_bracket_size={size}, "
                f"not in {sorted(_SIZES_BY_FORMAT.get(config.knockout_format, ()))} "
                f"for knockout_format={config.knockout_format!r}."
            )
        code_prefix = f"{stage.league.abbrev}#{stage.order}:"
        specs = plan_knockout(
            config.knockout_format,
            t=size,
            bracket_size=size,
            has_bronze=config.third_place_match,
            code_prefix=code_prefix,
        )
        return [
            Match.objects.create(
                stage=stage,
                sequence=spec.sequence,
                code=f"{code_prefix}{spec.label}",
                home_placeholder=spec.home_placeholder or _seed_label(spec.home_seed),
                away_placeholder=spec.away_placeholder or _seed_label(spec.away_seed),
            )
            for spec in specs
        ]


def generate_single_elim(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
    """Generate the whole bracket for ``stage`` inside one locked transaction.

    A bracket planned ahead (``plan_single_elim``) is filled by label instead: the seeds
    go into the first-round rows, every row keeps its time, table and referees, labels the
    teams no longer need are deleted and missing ones are created.
    """
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(
            stage,
            STAGE_TYPE_SINGLE_ELIM,
            supported=(*SUPPORTED_SE_BRACKET_SIZES, *PAGE_PLAYOFF_SIZES),
            lock_parents=("league",),
        )
        existing = list(
            Match.objects.select_for_update(of=("self",)).filter(stage=stage).order_by("pk")
        )
        if existing and not all(is_planned_row(m) for m in existing):
            assert_no_existing_matches(stage)
        # Entries are locked too: admin paths that re-point a team do not take the Stage lock.
        result = review(
            stage, config, propose_single_elim, load_roster(stage, for_update=True), edits
        )
        roster = result.proposal.roster
        matches = commit_review(stage, result, edits, fingerprint, confirmed_kinds)
        if matches.deleted or matches.changed:
            logger.info(
                "Planned bracket filled: stage=%s (pk=%s) deleted=%s changed=%s",
                stage.name,
                stage.pk,
                matches.deleted,
                matches.changed,
            )
        logger.info(
            "Single-elim fixtures generated: stage=%s (pk=%s) team_count=%d bracket_size=%d "
            "match_count=%d has_third_place_match=%s bronze_emitted=%s actor=%s",
            stage.name,
            stage.pk,
            len(roster),
            config.se_bracket_size,
            len(matches),
            config.third_place_match,
            matches[-1].code.endswith(":3RD"),
            getattr(actor, "username", None),
        )
        return matches


def team_count_problem(knockout_format, t, size=None):
    """Host-facing refusal when ``t`` teams cannot play the format, else ``None``."""
    if knockout_format == KNOCKOUT_PAGE_PLAYOFF and t < PAGE_PLAYOFF_SIZES[0]:
        return (
            f"A page playoff needs at least {PAGE_PLAYOFF_SIZES[0]} teams (has {t}). "
            "Add teams, or use a Final for two."
        )
    if knockout_format == KNOCKOUT_FINAL_THIRD and t != FINAL_THIRD_SIZE:
        return (
            f"Final and third place needs exactly {FINAL_THIRD_SIZE} teams (has {t}). "
            "Add or withdraw teams, or pick another knockout."
        )
    if knockout_format == KNOCKOUT_SINGLE_ROUND and size is not None and t != size:
        # Every team plays the round, so the count must fill it (no byes in one round).
        return (
            f"{_section(_round_labels(size)[0])} needs exactly {size} teams (has {t}). "
            "Add or withdraw teams, or pick another knockout."
        )
    return None


def plan_knockout(knockout_format, *, t, bracket_size, has_bronze, code_prefix=""):
    """``MatchSpec`` list for a knockout of the given format; pure, no DB."""
    if knockout_format == KNOCKOUT_PAGE_PLAYOFF:
        return _page_playoff_plan(t=t, bracket_size=bracket_size, code_prefix=code_prefix)
    if knockout_format == KNOCKOUT_FINAL_THIRD:
        return _final_third_plan(t=t, code_prefix=code_prefix)
    if knockout_format == KNOCKOUT_SINGLE_ROUND:
        return _single_round_plan(t=t, bracket_size=bracket_size)
    if knockout_format != KNOCKOUT_BRACKET:
        raise ValueError(f"Unknown knockout format {knockout_format!r}.")
    return _bracket_plan(
        t=t, bracket_size=bracket_size, has_bronze=has_bronze, code_prefix=code_prefix
    )


def _round_labels(round_size):
    """``F`` / ``SF1..2`` / ``QF1..4`` / ``R{N}:1..N/2``."""
    if round_size == 2:
        return ["F"]
    prefix = {4: "SF", 8: "QF"}.get(round_size, f"R{round_size}:")
    return [f"{prefix}{i}" for i in range(1, round_size // 2 + 1)]


class MatchSpec(NamedTuple):
    """One planned SE match; seeds are 1-based positions in the ordered entry list."""

    sequence: int
    label: str
    home_seed: int | None
    away_seed: int | None
    home_placeholder: str
    away_placeholder: str


def _bracket_plan(*, t, bracket_size, has_bronze, code_prefix=""):
    """Ordered ``MatchSpec`` list for ``t`` real teams in a ``bracket_size`` bracket.

    Walks the bracket round by round. A slot is ``None`` (virtual seat, seed > t), an
    int (team seed) or a str (feeder match label). A pairing with a virtual side emits
    no row; the real side advances. The bronze match is emitted last iff ``has_bronze``
    and both semi-finals are real rows.
    """
    if bracket_size not in SUPPORTED_SE_BRACKET_SIZES:
        raise ValueError(
            f"bracket_size must be one of {SUPPORTED_SE_BRACKET_SIZES} (got {bracket_size})."
        )
    if not (2 <= t <= bracket_size):
        raise ValueError(
            f"t must satisfy 2 <= t <= bracket_size (got t={t}, bracket_size={bracket_size})."
        )

    slots = [None if seat > t else seat for seat in _bracket_seed_order(bracket_size)]
    specs: list[MatchSpec] = []
    sf_codes: list[str] = []
    while len(slots) >= 2:
        labels = iter(_round_labels(len(slots)))
        next_slots = []
        for home, away in zip(slots[::2], slots[1::2], strict=True):
            if home is None or away is None:
                next_slots.append(away if home is None else home)
                continue
            label = next(labels)
            home_seed, home_placeholder = _side(home, code_prefix)
            away_seed, away_placeholder = _side(away, code_prefix)
            specs.append(
                MatchSpec(
                    len(specs) + 1, label, home_seed, away_seed, home_placeholder, away_placeholder
                )
            )
            if len(slots) == 4:
                sf_codes.append(f"{code_prefix}{label}")
            next_slots.append(label)
        slots = next_slots

    if has_bronze and len(sf_codes) == 2:
        specs.append(
            MatchSpec(
                len(specs) + 1,
                "3RD",
                None,
                None,
                f"{RUNNERUP_PREFIX}{sf_codes[0]}",
                f"{RUNNERUP_PREFIX}{sf_codes[1]}",
            )
        )
    return specs


def _side(slot, code_prefix):
    """``(seed, placeholder)`` for a real slot."""
    if isinstance(slot, str):
        return None, f"{WINNER_PREFIX}{code_prefix}{slot}"
    return slot, ""


def _bracket_seed_order(n):
    """1-based seeds in bracket-walk order: consecutive pairs are the R1 match-ups.

    ``order(2) = [1, 2]``; ``order(2k)`` expands each seed ``s`` to ``(s, 2k+1-s)``, so
    seeds 1 and 2 land in opposite halves. E.g. ``n=8 -> [1, 8, 4, 5, 2, 7, 3, 6]``.
    """
    if n == 2:
        return [1, 2]
    return [x for s in _bracket_seed_order(n // 2) for x in (s, n + 1 - s)]


def _page_playoff_plan(*, t, bracket_size, code_prefix=""):
    """Page playoff: 1st waits in the final; 2nd plays 3rd for the other place.

    ``PO`` is seed 2 v 3 and ``F`` is seed 1 v the winner of ``PO``. With 4 teams (a size-4
    config) ``3RD`` is seed 4 v the loser of ``PO``; with 3 there is no third-place match.
    """
    if bracket_size not in PAGE_PLAYOFF_SIZES:
        raise ValueError(f"bracket_size must be one of {PAGE_PLAYOFF_SIZES} (got {bracket_size}).")
    if not (PAGE_PLAYOFF_SIZES[0] <= t <= bracket_size):
        raise ValueError(
            f"t must satisfy 3 <= t <= bracket_size (got t={t}, bracket_size={bracket_size})."
        )
    playoff = f"{code_prefix}PO"
    specs = [
        MatchSpec(1, "PO", 2, 3, "", ""),
        MatchSpec(2, "F", 1, None, "", f"{WINNER_PREFIX}{playoff}"),
    ]
    if t == 4:
        specs.append(MatchSpec(3, "3RD", 4, None, "", f"{RUNNERUP_PREFIX}{playoff}"))
    return specs


def _final_third_plan(*, t, code_prefix=""):
    """Final and third place, no semi-finals: seed 1 v 2 for the title, 3 v 4 for third."""
    if t != FINAL_THIRD_SIZE:
        raise ValueError(f"t must be {FINAL_THIRD_SIZE} (got t={t}).")
    return [MatchSpec(1, "F", 1, 2, "", ""), MatchSpec(2, "3RD", 3, 4, "", "")]


def _single_round_plan(*, t, bracket_size):
    """One round and nothing else: seed 1 v N, 2 v N-1 ...; never a final or a third place.

    Labels ``SF1..2`` (4), ``QF1..4`` (8), ``R16:1..8`` (16). The winners and losers are ranked
    by ``soccer.results.stage_ranking`` (winners above losers, each half in the earlier stage's order).
    """
    if bracket_size not in SINGLE_ROUND_SIZES:
        raise ValueError(f"bracket_size must be one of {SINGLE_ROUND_SIZES} (got {bracket_size}).")
    if t != bracket_size:
        raise ValueError(f"t must be {bracket_size} (got t={t}).")
    labels = _round_labels(bracket_size)
    return [
        MatchSpec(i, label, i, bracket_size + 1 - i, "", "")
        for i, label in enumerate(labels, start=1)
    ]
