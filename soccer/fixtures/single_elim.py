"""Single-elim (seeded bracket) fixture planner, and planning a bracket before its teams are known."""

from typing import NamedTuple

from django.db import transaction

from core.models import tournament_tz
from soccer.fixtures.common import (
    FixtureGenerationError,
    actor_context,
    assert_no_existing_matches,
    lock_stage,
)
from soccer.fixtures.proposal import FixtureProposal, PlannedRow, ProposedMatch, Seat
from soccer.fixtures.rounds import round_of, round_of_teams
from soccer.models import (
    FINAL_THIRD_SIZE,
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    KNOCKOUT_SIZES,
    PAGE_PLAYOFF_SIZES,
    STAGE_TYPE_SINGLE_ELIM,
    Match,
    knockout_label,
)

# Placeholder prefixes; ``resolve`` matches dependents on these.
WINNER_PREFIX = "Winner of "
RUNNERUP_PREFIX = "Runner-up of "


def is_planned_row(match) -> bool:
    """A bracket row planned ahead: not played, no team in it, not a bye."""
    return (
        match.status == Match.Status.SCHEDULED
        and not match.is_bye
        and match.home_team_id is None
        and match.away_team_id is None
    )


def drawn_matches(stage):
    """The stage's matches without the rows planned ahead (``is_planned_row``): what it already
    has as fixtures."""
    return Match.objects.filter(stage=stage).exclude(
        status=Match.Status.SCHEDULED, is_bye=False, home_team=None, away_team=None
    )


def planned_rows(stage) -> list:
    """The stage's rows when all of them are a bracket planned ahead, else ``[]``."""
    rows = list(Match.objects.filter(stage=stage).select_related("field").order_by("pk"))
    return rows if rows and all(is_planned_row(m) for m in rows) else []


def _code_prefix(stage) -> str:
    return f"{stage.league.abbrev}#{stage.order}:"


def bracket_specs(stage, config, t=None) -> list[MatchSpec]:
    """The matches ``t`` teams play in the knockout of ``stage``; without ``t`` a full one."""
    return plan_knockout(
        config.knockout_format,
        t=config.se_bracket_size if t is None else t,
        bracket_size=config.se_bracket_size,
        has_bronze=config.third_place_match,
        code_prefix=_code_prefix(stage),
    )


def propose_single_elim(stage, config, roster) -> FixtureProposal:
    """The bracket ``stage`` would generate, without writing anything.

    One seat per bracket seed 1..t (the roster in seed order); byes are simply seats that
    skip round one. When the bracket was planned ahead (``plan_single_elim``) each match
    that has a planned row fills it by label, and the rows no longer needed are dropped.
    """
    roster = sorted(roster, key=lambda r: (r.seed is None, r.seed or 0, r.entry_id or 0))
    specs = bracket_specs(stage, config, len(roster))
    code_prefix = _code_prefix(stage)
    tz = tournament_tz(stage.league.tournament)
    existing = planned_rows(stage)
    unused = {m.code: m for m in existing}
    next_seq = max((m.sequence for m in existing), default=0) + 1
    matches, planned = [], {}
    for spec in specs:
        code = f"{code_prefix}{spec.label}"
        row = unused.pop(code, None)
        sequence = spec.sequence
        if row is not None:
            planned[row.pk] = PlannedRow.of(row, tz, spec.label)
            sequence = row.sequence
        elif existing:
            sequence = next_seq
            next_seq += 1
        matches.append(
            ProposedMatch(
                sequence=sequence,
                code=code,
                section=round_of(spec.label).title,
                home_seat=f"s{spec.home_seed}" if spec.home_seed else None,
                away_seat=f"s{spec.away_seed}" if spec.away_seed else None,
                home_placeholder=spec.home_placeholder,
                away_placeholder=spec.away_placeholder,
                fills=row.pk if row is not None else None,
                label=spec.label,
            )
        )
    return FixtureProposal(
        stage=stage,
        kind=STAGE_TYPE_SINGLE_ELIM,
        seats=[Seat(key=f"s{i}", team=row.team, seed=i) for i, row in enumerate(roster, start=1)],
        matches=matches,
        roster=roster,
        planned=planned,
        dropped=[PlannedRow.of(m, tz, m.code.removeprefix(code_prefix)) for m in unused.values()],
    )


def lock_planned_rows(stage) -> None:
    """Lock the rows a generated bracket fills; refuse a stage that has other matches."""
    rows = Match.objects.select_for_update(of=("self",)).filter(stage=stage).order_by("pk")
    if not all(is_planned_row(m) for m in rows):
        assert_no_existing_matches(stage)


def plan_single_elim(stage, *, actor=None):
    """Create the whole bracket of ``se_bracket_size`` as pairing-pending rows (no teams yet).

    Times, tables and referees can be set on them before the stage's teams are known;
    ``generate_fixtures`` later fills the seeds in by label.
    """
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(stage, STAGE_TYPE_SINGLE_ELIM)
        assert_no_existing_matches(stage)
        return [
            Match.objects.create(
                stage=stage,
                sequence=spec.sequence,
                code=f"{_code_prefix(stage)}{spec.label}",
                home_placeholder=spec.home_placeholder or f"Seed {spec.home_seed}",
                away_placeholder=spec.away_placeholder or f"Seed {spec.away_seed}",
            )
            for spec in bracket_specs(stage, config)
        ]


def team_count_problem(knockout_format, t, size):
    """Host-facing refusal when ``t`` teams cannot play a knockout of ``size``, else ``None``."""
    if t == 0:
        return "No active teams; add teams first."
    if t == 1:
        return "Single-elim needs at least 2 teams."
    if t > size:
        return (
            f"{t} teams exceed {knockout_label(knockout_format, size)}; widen the bracket "
            "or withdraw teams."
        )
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
    if knockout_format == KNOCKOUT_SINGLE_ROUND and t != size:
        # Every team plays the round, so the count must fill it (no byes in one round).
        return (
            f"{round_of_teams(size).title} needs exactly {size} teams (has {t}). "
            "Add or withdraw teams, or pick another knockout."
        )
    return None


class MatchSpec(NamedTuple):
    """One planned SE match; seeds are 1-based positions in the ordered entry list."""

    sequence: int
    label: str
    home_seed: int | None
    away_seed: int | None
    home_placeholder: str
    away_placeholder: str


def plan_knockout(
    knockout_format, *, t, bracket_size, has_bronze, code_prefix=""
) -> list[MatchSpec]:
    """The matches of a knockout in play order; pure, no DB. Refuses a size the format does not
    have and a number of teams that cannot play it."""
    if bracket_size not in KNOCKOUT_SIZES[knockout_format]:
        raise FixtureGenerationError(
            f"se_bracket_size={bracket_size} is not in {KNOCKOUT_SIZES[knockout_format]} "
            f"for knockout_format={knockout_format!r}."
        )
    if problem := team_count_problem(knockout_format, t, bracket_size):
        raise FixtureGenerationError(problem)
    return _PLANS[knockout_format](
        t=t, bracket_size=bracket_size, has_bronze=has_bronze, code_prefix=code_prefix
    )


def _bracket_plan(*, t, bracket_size, has_bronze, code_prefix):
    """Ordered ``MatchSpec`` list for ``t`` real teams in a ``bracket_size`` bracket.

    Walks the bracket round by round. A slot is ``None`` (virtual seat, seed > t), an
    int (team seed) or a str (feeder match label). A pairing with a virtual side emits
    no row; the real side advances. The bronze match is emitted last iff ``has_bronze``
    and both semi-finals are real rows.
    """
    slots = [None if seat > t else seat for seat in _bracket_seed_order(bracket_size)]
    specs: list[MatchSpec] = []
    sf_codes: list[str] = []
    while len(slots) >= 2:
        labels = iter(round_of_teams(len(slots)).labels)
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


def _page_playoff_plan(*, t, code_prefix, **_):
    """Page playoff: 1st waits in the final; 2nd plays 3rd for the other place.

    ``PO`` is seed 2 v 3 and ``F`` is seed 1 v the winner of ``PO``. With 4 teams (a size-4
    config) ``3RD`` is seed 4 v the loser of ``PO``; with 3 there is no third-place match.
    """
    playoff = f"{code_prefix}PO"
    specs = [
        MatchSpec(1, "PO", 2, 3, "", ""),
        MatchSpec(2, "F", 1, None, "", f"{WINNER_PREFIX}{playoff}"),
    ]
    if t == 4:
        specs.append(MatchSpec(3, "3RD", 4, None, "", f"{RUNNERUP_PREFIX}{playoff}"))
    return specs


def _final_third_plan(**_):
    """Final and third place, no semi-finals: seed 1 v 2 for the title, 3 v 4 for third."""
    return [MatchSpec(1, "F", 1, 2, "", ""), MatchSpec(2, "3RD", 3, 4, "", "")]


def _single_round_plan(*, bracket_size, **_):
    """One round and nothing else: seed 1 v N, 2 v N-1 ...; never a final or a third place.

    The winners and losers are ranked by ``soccer.results.stage_ranking`` (winners above losers,
    each half in the earlier stage's order).
    """
    return [
        MatchSpec(i, label, i, bracket_size + 1 - i, "", "")
        for i, label in enumerate(round_of_teams(bracket_size).labels, start=1)
    ]


_PLANS = {
    KNOCKOUT_BRACKET: _bracket_plan,
    KNOCKOUT_PAGE_PLAYOFF: _page_playoff_plan,
    KNOCKOUT_FINAL_THIRD: _final_third_plan,
    KNOCKOUT_SINGLE_ROUND: _single_round_plan,
}
