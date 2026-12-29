"""Manual referee assignment and the unassignments a conflict of interest forces.

Hard guards cover the structure (active, same tournament, scheduled, not a bye). A conflict
of interest needs an explicit confirmation from a referee manager; the other ``clean()``
rules (availability, league eligibility) are warnings. A referee loses an upcoming match
when a conflict is added for one of its teams (after a confirmation) or when a bracket slot
fills with such a team. Every one of those writes runs under the tournament lock.
"""

from __future__ import annotations

from auditlog.models import LogEntry
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.activity.audit import audit_context, created_changes, log_bulk, updated_changes
from core.archive import TournamentArchived, lock_tournament
from core.people.models import Person
from soccer.models import (
    Match,
    MatchReferee,
    Referee,
    RefereeTeamConflict,
    ScheduleTemplate,
    SoccerStageConfig,
)
from soccer.models.referee import conflict_of_interest_label, has_covering_availability
from soccer.referees.conflicts import conflict_map
from soccer.schedule import warnings as registry

# ``additional_data["event"]`` of the audit entries written for a conflict.
CONFLICT_OVERRIDE_EVENT = "referee_assigned"
CONFLICT_UNASSIGN_EVENT = "referee_removed"


def assignment_warnings(match, referee) -> list[str]:
    """Non-blocking soft issues for a manual assignment (may be empty)."""
    warnings: list[str] = []
    if match.scheduled_start is None:
        warnings.append(_("Match is not scheduled yet — availability can't be checked."))
    elif not has_covering_availability(referee, match):
        warnings.append(_("No availability window covering this match slot."))
    if not referee.league_eligibilities.filter(league_id=match.stage.league_id).exists():
        warnings.append(
            _("Referee is not marked eligible for %(league)s.")
            % {"league": match.stage.league.name}
        )
    if conflict := conflict_label(referee, match):
        warnings.append(f"{conflict[:1].upper()}{conflict[1:]}.")
    return warnings


class AssignmentError(Exception):
    pass


def _lock_tournament(match):
    """Lock the match's tournament; an archive that landed after the view's check refuses."""
    try:
        lock_tournament(match.stage.league.tournament_id)
    except TournamentArchived as exc:
        raise AssignmentError(str(exc)) from exc


class ConflictNeedsConfirmation(AssignmentError):
    """A manual assignment hits a conflict of interest; a referee manager may confirm it."""

    def __init__(self, referee, match, label: str):
        self.referee, self.match, self.label = referee, match, label
        super().__init__(
            _("%(referee)s has a %(conflict)s in %(match)s. Confirm to assign anyway.")
            % {"referee": referee, "conflict": label, "match": match.code}
        )


class PlayedNeedsConfirmation(AssignmentError):
    """The match has been played: its referees change only with the red confirmation (W-3).

    The result stays; only the record of who officiated changes. Never a refusal.
    """

    def __init__(self, match):
        self.match = match
        super().__init__(f"{match.code}: {registry.sentence(registry.PLAYED_MATCH)}")


def _check_assignable(current, confirm_played: bool) -> None:
    """Under the lock: the match takes referee changes (scheduled or played), and a played one
    only with the red confirmation."""
    if not current.is_assignable:
        raise AssignmentError(
            _("Referees can only be changed on matches that are scheduled or played.")
        )
    if current.is_played and not confirm_played:
        raise PlayedNeedsConfirmation(current)


class UnassignNeedsConfirmation(AssignmentError):
    """The new conflicts would unassign the referee from ``matches``; ask before doing it.

    ``affiliation``: the conflict comes from an edit of the referee's own organization or
    region, not from a team the host selected.
    """

    def __init__(self, referee, matches: list[Match], *, affiliation: bool = False):
        self.referee, self.matches, self.affiliation = referee, matches, affiliation
        codes = ", ".join(match.code for match in matches)
        text = (
            _(
                "%(name)s is assigned to %(matches)s with a conflicting team. "
                "Confirm to unassign them from those matches."
            )
            if affiliation
            else _(
                "%(name)s is assigned to %(matches)s with a selected team. "
                "Confirm to unassign them from those matches."
            )
        )
        super().__init__(text % {"name": referee.person.full_name, "matches": codes})


class AffiliationNeedsConfirmation(AssignmentError):
    """A team's new organization or region would unassign referees; ask before doing it.

    ``rows`` is ``[(match, referee)]``: one entry per assignment that would go.
    """

    def __init__(self, team, rows):
        self.team, self.rows = team, rows
        super().__init__(
            ngettext(
                "%(team)s's new organization or region conflicts with %(n)s assigned "
                "referee(s). Confirm to unassign them.",
                "%(team)s's new organization or region conflicts with %(n)s assigned "
                "referee(s). Confirm to unassign them.",
                len(rows),
            )
            % {"team": team.name, "n": len(rows)}
        )


def assign_referee(
    match,
    referee,
    role: str = MatchReferee.Role.MAIN,
    *,
    actor=None,
    confirm_conflict=False,
    confirm_played=False,
    opened_in_app=False,
) -> MatchReferee:
    """Assign with the hard guards; ``bulk_create`` bypasses the soft ``clean()`` checks.

    A conflict of interest raises :class:`ConflictNeedsConfirmation` unless
    ``confirm_conflict``; a confirmed one is marked in the audit entry. It is checked under
    the tournament lock that ``update_conflicts`` also takes, so the two cannot interleave.

    ``opened_in_app`` marks an assignment the referee made by opening the match in the app
    (D-W-3): the conflict is recorded but *not* confirmed by a host, so it stays flagged.
    """
    if role not in MatchReferee.Role.values:
        raise AssignmentError(_("Unknown referee role %(role)s.") % {"role": repr(role)})
    if not referee.active:
        raise AssignmentError(_("Referee is not active and cannot be assigned."))
    if referee.tournament_id != match.stage.league.tournament_id:
        raise AssignmentError(_("Referee belongs to a different tournament."))
    if match.is_bye:
        raise AssignmentError(_("Cannot assign a referee to a bye match."))
    try:
        with transaction.atomic():
            _lock_tournament(match)
            current = Match.objects.select_for_update().get(pk=match.pk)
            _check_assignable(current, confirm_played)
            conflict = conflict_label(referee, current)
            if conflict and not confirm_conflict:
                raise ConflictNeedsConfirmation(referee, current, conflict)
            rows = MatchReferee.objects.bulk_create(
                [MatchReferee(match=match, referee=referee, role=role, pinned=True)]
            )
            if conflict:
                with translation.override("en"):  # the activity log has one language
                    conflict = conflict_label(referee, current)
            override = {"event": CONFLICT_OVERRIDE_EVENT, "conflict": conflict}
            if opened_in_app:
                override["opened_in_app"] = True
            log_bulk(
                rows,
                action=LogEntry.Action.CREATE,
                actor=actor,
                changes_for=created_changes,
                extra=override if conflict else None,
            )
            Match.objects.filter(pk=match.pk).update(version=F("version") + 1)
    except IntegrityError as exc:
        raise AssignmentError(
            _("%(referee)s is already assigned to %(match)s.")
            % {"referee": referee, "match": match.code}
        ) from exc
    return rows[0]


def ensure_user_assigned(match, user, *, actor=None):
    """Add the referee behind ``user`` to ``match`` when they open it in the referee app.

    Goes through :func:`assign_referee`, so the audit log and guards apply. Returns the new
    ``MatchReferee``, or ``None`` when ``user`` is no active referee of the tournament (a host
    opening the match) or is already assigned. A conflict of interest does not stop it (never
    block): the referee is added and the assignment is flagged (``opened_in_app``) so that it
    stays an open conflict for the committee to resolve. Use :func:`conflict_label` for the
    caller's message.
    """
    if user is None or not user.is_authenticated:
        return None
    referee = Referee.objects.filter(
        person__user=user,
        person__status=Person.Status.APPROVED,
        tournament_id=match.stage.league.tournament_id,
        active=True,
    ).first()
    if referee is None or MatchReferee.objects.filter(match=match, referee=referee).exists():
        return None
    has_main = MatchReferee.objects.filter(match=match, role=MatchReferee.Role.MAIN).exists()
    role = MatchReferee.Role.ASSISTANT if has_main else MatchReferee.Role.MAIN
    try:
        return assign_referee(
            match, referee, role, actor=actor or user, confirm_conflict=True, opened_in_app=True
        )
    except AssignmentError:
        return None


def assignable_referees(match):
    """Active referees in the match's tournament not already assigned, in seniority order."""
    assigned_ids = MatchReferee.objects.filter(match=match).values_list("referee_id", flat=True)
    return (
        Referee.objects.filter(tournament_id=match.stage.league.tournament_id, active=True)
        .exclude(pk__in=assigned_ids)
        .select_related("person")
    )


def conflict_label(referee, match) -> str | None:
    """Why ``referee`` should not take ``match`` because of a team conflict, else ``None``.

    Names the teams but never the host-only ``reason``.
    """
    return conflict_labels(match, [referee.pk]).get(referee.pk)


def conflict_labels(match, referee_ids) -> dict[int, str]:
    """Referee id -> :func:`conflict_label` for every conflicted referee.

    Covers the rules the tournament has switched on: a recorded conflict, the same
    organization and the same region (see :mod:`soccer.referees.conflicts`).
    """
    team_ids = {match.home_team_id, match.away_team_id} - {None}
    if not team_ids or not referee_ids:
        return {}
    found = conflict_map(referee_ids, team_ids, tournament_id=match.stage.league.tournament_id)
    return {
        referee_id: conflict_of_interest_label(match, conflicted)
        for referee_id, conflicted in found.items()
    }


def assign_choices(match) -> list[dict]:
    """The manual picker's options: each assignable referee and their conflict (if any)."""
    referees = list(assignable_referees(match))
    conflicts = conflict_labels(match, [ref.pk for ref in referees])
    return [{"referee": ref, "conflict": conflicts.get(ref.pk)} for ref in referees]


def scheduled_assignments_against(referee, team_ids, *, lock=False) -> list[Match]:
    """Matches still to play where ``referee`` is assigned and a team in ``team_ids`` plays.

    ``lock`` takes their rows (after the tournament lock, like ``assign_referee``), so a
    result saved meanwhile drops the match from the list instead of losing its referee.
    """
    if referee.pk is None or not team_ids:
        return []
    matches = (
        Match.objects.filter(
            match_referees__referee=referee, status=Match.Status.SCHEDULED, is_bye=False
        )
        .filter(Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids))
        .order_by("scheduled_start", "code", "pk")
    )
    if lock:
        matches = matches.select_for_update(of=("self",))
    return list(matches)


def conflicted_assignments(
    *, referee=None, team=None, tournament_id=None, lock=False, referee_ids=None, team_ids=None
) -> dict:
    """``{(match pk, referee pk): (row, match, {team id: kinds})}`` of upcoming assignments
    that conflict now, for one ``referee``'s assignments, one ``team``'s matches or a whole
    tournament (a CSV import can touch many).

    Reads the stored organizations and regions, so call it before and after an affiliation
    edit and compare. ``lock`` takes the ``MatchReferee`` rows, after the tournament lock;
    the match rows are only read (every writer takes the tournament lock first).
    ``referee_ids`` / ``team_ids`` narrow a tournament-wide read to the referees or teams a
    CSV file names, so a preview does not read every assignment twice.
    """
    rows = MatchReferee.objects.filter(
        match__status=Match.Status.SCHEDULED, match__is_bye=False
    ).select_related("match__stage__league", "match__home_team", "match__away_team", "referee")
    if referee is not None:
        rows = rows.filter(referee=referee)
    if team is not None:
        rows = rows.filter(Q(match__home_team=team) | Q(match__away_team=team))
    if tournament_id is not None:
        rows = rows.filter(match__stage__league__tournament_id=tournament_id)
    if referee_ids is not None:
        rows = rows.filter(referee_id__in=list(referee_ids))
    if team_ids is not None:
        ids = list(team_ids)
        rows = rows.filter(Q(match__home_team_id__in=ids) | Q(match__away_team_id__in=ids))
    if lock:
        rows = rows.select_for_update(of=("self",))
    rows = list(rows.order_by("match__scheduled_start", "match__code", "pk"))
    if not rows:
        return {}
    tournament_id = rows[0].match.stage.league.tournament_id
    teams = {
        team_id
        for row in rows
        for team_id in (row.match.home_team_id, row.match.away_team_id)
        if team_id is not None
    }
    found = conflict_map({row.referee_id for row in rows}, teams, tournament_id=tournament_id)
    result = {}
    for row in rows:
        hit = {
            team_id: kinds
            for team_id, kinds in found.get(row.referee_id, {}).items()
            if team_id in (row.match.home_team_id, row.match.away_team_id)
        }
        if hit:
            result[(row.match_id, row.referee_id)] = (row, row.match, hit)
    return result


def settle_affiliation_conflicts(
    before, *, referee=None, team=None, tournament_id=None, confirmed=(), confirm_all=False
) -> list:
    """Unassign what an organization or region edit made conflict since ``before``.

    ``before`` is :func:`conflicted_assignments` read before the edit was saved; call this
    after it, under the tournament lock. Raises ``UnassignNeedsConfirmation`` (a referee's
    edit) or ``AffiliationNeedsConfirmation`` (a team's) unless every affected match is in
    ``confirmed`` (the pks the host ticked) or ``confirm_all`` (an import's single tick); the
    caller's transaction then rolls the edit back. A conflict that already existed (and was confirmed on assignment) is left alone.
    """
    after = conflicted_assignments(
        referee=referee, team=team, tournament_id=tournament_id, lock=True
    )
    new = [after[key] for key in after if key not in before]
    if not new:
        return []
    confirmed = set(confirmed)
    if not confirm_all and any(match.pk not in confirmed for _row, match, _hit in new):
        if referee is None and team is None:
            raise ImportNeedsConfirmation(describe_conflicts(new))
        if referee is not None:
            raise UnassignNeedsConfirmation(
                referee, list({match.pk: match for _r, match, _h in new}.values()), affiliation=True
            )
        raise AffiliationNeedsConfirmation(team, [(match, row.referee) for row, match, _h in new])
    for row, match, hit in new:
        _unassign([row], match, {row.referee_id: hit})
    Match.objects.filter(pk__in={match.pk for _r, match, _h in new}).update(
        version=F("version") + 1
    )
    return new


class ImportNeedsConfirmation(AssignmentError):
    """A CSV import would make assigned referees conflict; the host must tick to unassign."""

    def __init__(self, conflicts: list[dict]):
        self.conflicts = conflicts
        super().__init__(
            ngettext(
                "%(n)s assigned referee would conflict with a team after this import.",
                "%(n)s assigned referees would conflict with a team after this import.",
                len(conflicts),
            )
            % {"n": len(conflicts)}
        )


def describe_conflicts(new) -> list[dict]:
    """JSON-safe lines for the import preview: who, which match, and the derived reason."""
    return [
        {
            "referee": row.referee.person.full_name.strip(),
            "match": match.code,
            "reason": conflict_of_interest_label(match, hit),
        }
        for row, match, hit in new
    ]


class _Undo(Exception):
    pass


def affiliation_conflicts_if(
    tournament_id, change, *, referee_ids=None, team_ids=None
) -> list[dict]:
    """What ``change()`` (writes of organizations or regions) would newly conflict, undone.

    For the import preview: runs ``change`` in a savepoint that is always rolled back, and
    returns :func:`describe_conflicts` of the upcoming assignments that conflict after it but
    did not before. ``referee_ids`` / ``team_ids`` (the rows the file updates) limit what is read.
    """
    found: list[dict] = []
    try:
        with transaction.atomic():
            scope = {"referee_ids": referee_ids, "team_ids": team_ids}
            before = conflicted_assignments(tournament_id=tournament_id, **scope)
            change()
            after = conflicted_assignments(tournament_id=tournament_id, **scope)
            found = describe_conflicts([after[key] for key in after if key not in before])
            raise _Undo
    except _Undo:
        pass
    return found


def _unassign(rows, match, conflicts_of) -> None:
    """Delete ``rows`` one at a time so auditlog logs each, marked with its conflict.

    ``conflicts_of`` maps a referee id to the conflicted teams (ids, or ``{id: kinds}``).
    """
    for row in rows:
        with translation.override("en"):  # the activity log has one language
            conflict = conflict_of_interest_label(match, conflicts_of[row.referee_id])
        marker = {"event": CONFLICT_UNASSIGN_EVENT, "conflict": conflict}
        with audit_context(additional_data=marker):
            row.delete()


def unassign_conflicted_referees(match, team_ids) -> list[MatchReferee]:
    """Unassign the referees with a conflict against ``team_ids``, newly placed in ``match``.

    For a bracket slot that just filled: the caller holds the tournament lock and the
    match row, and saves the match afterwards (which bumps its version). Conflicts with a
    team already in the match are left alone: those were confirmed on assignment.
    Recorded, same-organization and same-region conflicts count, as the tournament
    switched them on.
    """
    team_ids = set(team_ids) - {None}
    if not team_ids:
        return []
    assigned = list(
        MatchReferee.objects.filter(match=match).select_related("referee__person").order_by("pk")
    )
    found = conflict_map(
        [row.referee_id for row in assigned],
        team_ids,
        tournament_id=match.stage.league.tournament_id,
    )
    rows = [row for row in assigned if row.referee_id in found]
    _unassign(rows, match, found)
    return rows


def required_referees(stage) -> int:
    """Referees each match of ``stage`` should have, as auto-place counts them.

    The stage's own ``SoccerStageConfig.referees_per_match`` (#376) wins, so a stage set
    to 0 never needs one; else the schedule template's count (1 without one).
    """
    own = (
        SoccerStageConfig.objects.filter(stage=stage)
        .values_list("referees_per_match", flat=True)
        .first()
    )
    if own is not None:
        return own
    try:
        return stage.league.tournament.schedule_template.referees_per_match
    except ScheduleTemplate.DoesNotExist:
        return 1


def needs_referee(match, assigned: int, required: int) -> bool:
    """A scheduled, non-bye match with fewer referees than its stage asks for."""
    return match.status == Match.Status.SCHEDULED and not match.is_bye and assigned < required


def remove_referee(match, mr_pk, *, confirm_played=False) -> bool:
    """Delete the assignment row scoped to ``match``; True if one was removed.

    A played match asks for the red confirmation first (``confirm_played``)."""
    with transaction.atomic():
        _lock_tournament(match)
        current = Match.objects.select_for_update().get(pk=match.pk)
        _check_assignable(current, confirm_played)
        deleted, _ = MatchReferee.objects.filter(match=match, pk=mr_pk).delete()
        if deleted:
            Match.objects.filter(pk=match.pk).update(version=F("version") + 1)
        return bool(deleted)


def unassign_from(referee, match_ids) -> list[Match]:
    """Take ``referee`` off the ``match_ids`` still to play (hours closed under them, after
    the host's confirmation), one row at a time so auditlog logs each; the matches it left."""
    with transaction.atomic():
        lock_tournament(referee.tournament_id)
        rows = list(
            MatchReferee.objects.select_for_update(of=("self",))
            .filter(
                referee=referee,
                match_id__in=list(match_ids),
                match__status=Match.Status.SCHEDULED,
            )
            .select_related("match")
            .order_by("match__scheduled_start", "match__code", "pk")
        )
        for row in rows:
            row.delete()
        if rows:
            Match.objects.filter(pk__in={row.match_id for row in rows}).update(
                version=F("version") + 1
            )
    return [row.match for row in rows]


def set_pinned(match, mr_pk, pinned: bool, *, actor=None) -> bool:
    """Pin or unpin one assignment of ``match``; True when the flag changed.

    A pinned assignment is kept by the referee planner, even by "Re-plan". Runs under the
    tournament lock and is audit-logged.
    """
    with transaction.atomic():
        _lock_tournament(match)
        current = Match.objects.select_for_update().get(pk=match.pk)
        # A pin is the planner's flag, not who officiated: no confirmation, even when played.
        _check_assignable(current, confirm_played=True)
        row = MatchReferee.objects.filter(match=match, pk=mr_pk).first()
        if row is None or row.pinned == pinned:
            return False
        changes = updated_changes(row, pinned=pinned)
        MatchReferee.objects.filter(pk=row.pk).update(pinned=pinned)
        row.pinned = pinned
        log_bulk([row], action=LogEntry.Action.UPDATE, actor=actor, changes_for=lambda _: changes)
        return True


def update_conflicts(referee, *, add=(), remove=(), reason: str = "", unassign=()) -> None:
    """Add / remove team conflicts one row at a time, so auditlog logs each change.

    Teams that already have a conflict are skipped, so a repeated submit changes nothing.
    Runs under the tournament lock ``assign_referee`` takes, so an archive that committed
    after the caller's check raises ``TournamentArchived``. If the referee is assigned to
    upcoming matches of an added team, raises :class:`UnassignNeedsConfirmation` unless
    every such match is in ``unassign`` (the pks the user confirmed); confirmed ones lose
    the referee. ``reason`` only applies to the added rows.
    """
    add, remove, unassign = set(add), set(remove), set(unassign)
    with transaction.atomic():
        lock_tournament(referee.tournament_id)
        add -= set(referee.conflicts.filter(team_id__in=add).values_list("team_id", flat=True))
        matches = scheduled_assignments_against(referee, add, lock=True)
        if any(match.pk not in unassign for match in matches):
            raise UnassignNeedsConfirmation(referee, matches)
        for match in matches:
            rows = MatchReferee.objects.filter(match=match, referee=referee)
            _unassign(list(rows), match, {referee.pk: add})
        if matches:
            Match.objects.filter(pk__in=[match.pk for match in matches]).update(
                version=F("version") + 1
            )
        for team_id in sorted(add):
            RefereeTeamConflict.objects.get_or_create(
                referee=referee, team_id=team_id, defaults={"reason": reason}
            )
        for row in referee.conflicts.filter(team_id__in=remove):
            row.delete()
