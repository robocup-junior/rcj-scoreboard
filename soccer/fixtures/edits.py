"""Hand edits to a fixture proposal: swap teams between seats, bench or bring in teams (#375).

The edits travel as request parameters (``seat-<key>=<team id>``, ``bench=<id>``,
``bring=<id>``), never as a draft model: the preview GET and the commit POST both rebuild the
proposal from the database plus the same parameters. Planning with edits writes nothing;
``apply_entry_edits`` is the commit-time write, under the generator's locks.
"""

from contextlib import nullcontext
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.utils import translation
from django.utils.translation import gettext as _

from core.activity.audit import audit_context, log_change
from core.i18n.catalogs import ENGLISH
from core.models import StageEntry, Team
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.fill_checks import FillNeedsConfirmation, fill_problems
from soccer.fixtures.proposal import FixtureProposal, RosterRow, StaleProposal
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM

SEAT_PREFIX = "seat-"
RENDERED_ROSTER = "rendered-roster"


def _not_a_team(value) -> FixtureGenerationError:
    return FixtureGenerationError(_("%(value)s is not a team id.") % {"value": repr(value)})


def _ids(values) -> frozenset[int]:
    out = set()
    for value in values:
        try:
            out.add(int(value))
        except TypeError, ValueError:
            raise _not_a_team(value) from None
    return frozenset(out)


@dataclass(frozen=True)
class FixtureEdits:
    """``assignment`` maps seat keys to team ids; ``bench`` / ``bring`` are team ids."""

    assignment: dict[str, int] = field(default_factory=dict)
    bench: frozenset[int] = frozenset()
    bring: frozenset[int] = frozenset()
    # Team ids of the roster the form was rendered with (``None``: not sent). Seat values
    # are only meaningful against that roster; see ``review``.
    rendered_roster: frozenset[int] | None = None

    def __bool__(self):
        return bool(self.assignment or self.bench or self.bring)

    @classmethod
    def from_params(cls, params) -> FixtureEdits:
        """Parse a ``QueryDict`` (GET preview) or ``POST`` the same way."""
        assignment = {}
        for name in params:
            if name.startswith(SEAT_PREFIX) and (value := params.get(name)):
                try:
                    assignment[name[len(SEAT_PREFIX) :]] = int(value)
                except ValueError:
                    raise _not_a_team(value) from None
        return cls(
            assignment=assignment,
            bench=_ids(params.getlist("bench")),
            bring=_ids(params.getlist("bring")),
            rendered_roster=(
                _ids(v for v in params.get(RENDERED_ROSTER, "").split(",") if v)
                if RENDERED_ROSTER in params
                else None
            ),
        )


@dataclass
class EditReview:
    """The plan with the edits applied, plus what was refused or dropped."""

    proposal: FixtureProposal
    errors: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    benched: list = field(default_factory=list)  # teams
    brought: list = field(default_factory=list)  # teams


def build_roster(stage, base_roster, edits: FixtureEdits):
    """``(roster, benched_teams, brought_teams)``: the base roster minus benched plus brought in.

    A brought-in team that replaces a benched one (paired in order) takes its group and seed;
    any further one joins ungrouped and unseeded (a bracket seeds it last). A team that
    already has a withdrawn entry in the stage reuses it.
    """
    by_id = {row.team.pk: row for row in base_roster}
    unknown = sorted(edits.bench - set(by_id))
    if unknown:
        raise FixtureGenerationError(
            _("Cannot bench team(s) %(teams)s: not in this stage's roster.") % {"teams": unknown}
        )
    both = edits.bench & edits.bring
    if both:
        raise FixtureGenerationError(
            _("Team(s) %(teams)s are both benched and brought in.") % {"teams": sorted(both)}
        )
    already = sorted(edits.bring & set(by_id))
    if already:
        raise FixtureGenerationError(
            _("Team(s) %(teams)s are already playing in this stage.") % {"teams": already}
        )
    league_teams = {t.pk: t for t in Team.objects.filter(league=stage.league, pk__in=edits.bring)}
    foreign = sorted(edits.bring - set(league_teams))
    if foreign:
        raise FixtureGenerationError(
            _("Team(s) %(teams)s do not belong to %(league)s.")
            % {"teams": foreign, "league": stage.league.abbrev}
        )
    existing = {
        e.team_id: e for e in StageEntry.objects.filter(stage=stage, team_id__in=edits.bring)
    }

    benched_rows = [row for row in base_roster if row.team.pk in edits.bench]
    roster = [row for row in base_roster if row.team.pk not in edits.bench]
    brought_teams = [league_teams[pk] for pk in sorted(edits.bring)]
    for i, team in enumerate(brought_teams):
        replaces = benched_rows[i] if i < len(benched_rows) else None
        entry = existing.get(team.pk)
        roster.append(
            RosterRow(
                team=team,
                group=replaces.group if replaces else (entry.group if entry else None),
                seed=replaces.seed if replaces else (entry.seed if entry else None),
                entry_id=entry.pk if entry else None,
            )
        )
    return roster, [row.team for row in benched_rows], brought_teams


def apply_assignment(proposal: FixtureProposal, assignment: dict[str, int]):
    """Move teams between seats; returns ``(errors, notices)`` and updates the proposal.

    Entries naming an unknown seat or a team outside the roster are dropped with a notice (a
    roster change re-plans the structure). Overrides must not seat a team twice; the other
    seats keep their planned teams, or the left-over teams in planned order.
    """
    teams = {row.team.pk: row.team for row in proposal.roster}
    seat_keys = {seat.key for seat in proposal.seats}
    notices, errors = [], []
    wanted = {}
    for key, team_id in assignment.items():
        if key not in seat_keys or team_id not in teams:
            notices.append(
                _("A swap involving %(team)s no longer applies and was dropped.")
                % {"team": teams[team_id].name}
                if team_id in teams
                else _("A swap involving a removed team no longer applies and was dropped.")
            )
            continue
        wanted[key] = team_id
    counts = {}
    for team_id in wanted.values():
        counts[team_id] = counts.get(team_id, 0) + 1
    errors += [
        _("%(team)s is seated twice.") % {"team": teams[t].name} for t, n in counts.items() if n > 1
    ]
    if errors:
        return errors, notices
    used = set(wanted.values())
    free = [seat for seat in proposal.seats if seat.key not in wanted]
    pool = [seat.team for seat in proposal.seats if seat.team.pk not in used]
    final = {key: teams[team_id] for key, team_id in wanted.items()}
    for seat in free:  # a seat keeps its planned team while that team is still unplaced
        if seat.team in pool:
            final[seat.key] = seat.team
            pool.remove(seat.team)
    pool_iter = iter(pool)
    for seat in free:
        if seat.key not in final:
            final[seat.key] = next(pool_iter)
    proposal.assignment = final
    return errors, notices


def moved_seats(proposal: FixtureProposal):
    """``[(seat, new_team)]`` for seats whose team differs from the plan."""
    return [
        (seat, proposal.assignment[seat.key])
        for seat in proposal.seats
        if proposal.assignment[seat.key].pk != seat.team.pk
    ]


def review(stage, config, planner, base_roster, edits: FixtureEdits | None) -> EditReview:
    """Plan ``stage`` with ``edits`` applied. Planning errors raise ``FixtureGenerationError``."""
    edits = edits or FixtureEdits()
    roster, benched, brought = build_roster(stage, base_roster, edits)
    proposal = planner(stage, config, roster)
    assignment, stale_notice = edits.assignment, []
    if (
        assignment
        and edits.rendered_roster is not None
        and edits.rendered_roster != {row.team.pk for row in roster}
    ):
        # The form's seat values describe the old team list: every select is submitted, not
        # only the swapped ones, so applying them would scramble the new plan.
        assignment = {}
        stale_notice = [
            _("Pairings were re-planned for the new team list; seat changes were reset.")
        ]
    errors, notices = apply_assignment(proposal, assignment)
    notices = stale_notice + notices
    return EditReview(proposal, errors, notices, benched, brought)


def warnings_for(stage, review_: EditReview) -> list[tuple[str | None, str]]:
    """``[(match code or None, text)]``: shown, never blocking."""
    from soccer.fixtures.swiss import _played_pairs, prior_bye_team_ids
    from soccer.models import STAGE_TYPE_SWISS
    from soccer.services.stage_source import expected_team_ids

    proposal = review_.proposal
    found = []
    if stage.stage_type == STAGE_TYPE_SWISS:
        played, byes = _played_pairs(stage), prior_bye_team_ids(stage)
        for m in proposal.matches:
            home = proposal.team_at(m.home_seat)
            if m.is_bye:
                if home.pk in byes:
                    found.append((m.code, _("%(team)s already had a bye.") % {"team": home.name}))
                continue
            away = proposal.team_at(m.away_seat)
            if frozenset({home.pk, away.pk}) in played:
                text = _("Rematch: %(home)s and %(away)s already played.")
                found.append((m.code, text % {"home": home.name, "away": away.name}))
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        for seat, team in moved_seats(proposal):
            text = _("%(team)s now sits at seed %(seed)s, out of seed order.")
            found.append((None, text % {"team": team.name, "seed": seat.seed}))
    found += [(p.code, p.text) for p in fill_problems(stage, proposal)]
    if review_.brought and (expected := expected_team_ids(stage)):
        ids, source = expected
        found += [
            (
                None,
                _("%(team)s did not qualify from %(stage)s.")
                % {"team": team.name, "stage": source.name},
            )
            for team in review_.brought
            if team.pk not in ids
        ]
    return found


def commit_review(stage, review_: EditReview, edits, fingerprint, confirmed_kinds=None):
    """The locked commit shared by the generators: check, write the edits, matches, freeze.

    ``confirmed_kinds`` (the warning kinds the host confirmed): when given, a planned row
    whose new teams overlap, break the rest threshold or hear very late is refused with
    ``FillNeedsConfirmation`` unless its kind is confirmed. ``None`` (automatic pairing,
    service callers) checks nothing and never blocks; the schedule scan still flags them.
    """
    from soccer.fixtures.common import freeze_active_entries
    from soccer.fixtures.proposal import check_fingerprint, write_matches

    if review_.errors:  # the host's own mistake first: it is what they need to fix
        raise FixtureGenerationError(" ".join(review_.errors))
    if edits and edits.assignment and review_.notices:
        # The seat changes the host reviewed no longer fit the team list (reset, or dropped
        # in part). The preview may re-plan; a commit must not quietly write the default
        # pairing instead of what was reviewed (U018). The view shows a fresh preview.
        raise StaleProposal(
            _(
                "The team list changed after these pairings were reviewed, so the seat changes "
                "no longer fit. Nothing was generated; review the updated pairings and generate "
                "again."
            )
        )
    check_fingerprint(review_.proposal, fingerprint)
    problems = []
    if confirmed_kinds is not None:
        problems = fill_problems(stage, review_.proposal)
        if any(p.kind not in confirmed_kinds for p in problems):
            raise FillNeedsConfirmation(problems)
    with edit_audit_context(stage, review_):
        if edits:
            apply_entry_edits(stage, review_)
        matches = write_matches(stage, review_.proposal)
        freeze_active_entries(stage)
        by_code = {m.code: m for m in matches}
        for problem in problems:
            if problem.code in by_code:  # the confirmation is logged on the match, in English
                with translation.override(ENGLISH):
                    text = problem.text
                log_change(
                    by_code[problem.code],
                    action=LogEntry.Action.UPDATE,
                    changes={f"confirmed_{problem.kind}": ["", text]},
                )
    return matches


def edits_audit_data(stage, review_: EditReview) -> dict:
    proposal = review_.proposal
    return {
        "swaps": [
            {"seat": seat.key, "from": seat.team.name, "to": team.name}
            for seat, team in moved_seats(proposal)
        ],
        "benched": [team.name for team in review_.benched],
        "brought_in": [team.name for team in review_.brought],
    }


def edit_audit_context(stage, review_: EditReview):
    """Attach the edits to every log entry the commit writes, so Activity shows them."""
    if not (moved_seats(review_.proposal) or review_.benched or review_.brought):
        return nullcontext()
    return audit_context(additional_data={"fixture_edits": edits_audit_data(stage, review_)})


def apply_entry_edits(stage, review_: EditReview) -> None:
    """Write the roster and seat edits to the stage's entries (caller holds the locks).

    Benched: the entry is deleted before the stage froze, withdrawn after. Brought in: the
    entry is created, or a withdrawn one re-activated. Moved seats store their group and seed
    on the team's entry, so a later unfreeze and regenerate reproduces them.
    """
    frozen = stage.entries.filter(frozen_at__isnull=False).exists()
    entries = {e.team_id: e for e in stage.entries.select_for_update(of=("self",))}
    for team in review_.benched:
        entry = entries[team.pk]
        if frozen:
            entry.status = StageEntry.Status.WITHDRAWN
            entry.save(update_fields=["status"])
        else:
            entry.delete()
            del entries[team.pk]
    roster_rows = {row.team.pk: row for row in review_.proposal.roster}
    for team in review_.brought:
        row = roster_rows[team.pk]
        entry = entries.get(team.pk)
        if entry is None:
            entries[team.pk] = StageEntry.objects.create(
                stage=stage, team=team, group=row.group, seed=row.seed
            )
        else:
            entry.status = StageEntry.Status.ACTIVE
            entry.group, entry.seed = row.group, row.seed
            entry.save(update_fields=["status", "group", "seed"])
    _store_moved_seats(stage, review_.proposal, entries)


def _store_moved_seats(stage, proposal, entries) -> None:
    """Make the seat order the entries' own: explicit seeds (and groups) for what moved.

    A round-robin group with a moved seat gets seeds 1..n in seat order; a bracket gets
    seeds 1..t. Without that, unseeded teams would sort back in by id on a regenerate.
    """
    if stage.stage_type not in (STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM):
        return  # Swiss pairings follow the standings; a swap is only for this round
    moved = moved_seats(proposal)
    if not moved:
        return
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        groups = {seat.group for seat, _team in moved}
        seats = [seat for seat in proposal.seats if seat.group in groups]
    else:
        seats = proposal.seats
    for seat in seats:
        entry = entries.get(proposal.assignment[seat.key].pk)
        if entry is None:
            continue
        group = seat.group if stage.stage_type == STAGE_TYPE_ROUND_ROBIN else entry.group
        changed = [f for f, v in (("group", group), ("seed", seat.seed)) if getattr(entry, f) != v]
        if changed:
            entry.group, entry.seed = group, seat.seed
            entry.save(update_fields=changed)


__all__ = [
    "EditReview",
    "FixtureEdits",
    "apply_assignment",
    "apply_entry_edits",
    "build_roster",
    "commit_review",
    "edit_audit_context",
    "moved_seats",
    "review",
    "warnings_for",
]
