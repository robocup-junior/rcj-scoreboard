"""Apply a saved plan under the tournament lock (#382 S4).

One transaction: lock the tournament (``TournamentArchived`` when it is archived, shown as a
423), re-read each accepted match and compare its fingerprint with the draft's, re-check
every new row against a fresh picture of the tournament, then delete and create rows with
the actor on every audit entry. A match that changed since the plan is refused, and the
rest still goes ahead.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F

from core.activity.audit import created_changes, log_bulk
from core.archive import lock_tournament
from soccer.fixtures.common import actor_context
from soccer.models import Match, MatchReferee, Referee
from soccer.refplan.snapshot import match_fingerprint
from soccer.schedule import warnings as registry
from soccer.schedule.occupancy import _build_preload, _ref_eligible_for_slot, _span
from soccer.schedule.timing import effective_match_duration


class MovesNeedConfirmation(Exception):
    """Accepted matches would lose unpinned referees and the host has not confirmed."""

    def __init__(self, moves: int):
        self.moves = moves
        super().__init__(registry.referee_moves(moves))


@dataclass
class ApplyOutcome:
    applied: list[str] = field(default_factory=list)  # match codes
    refused: list[tuple[str, str]] = field(default_factory=list)  # (match code, why)
    created: int = 0
    deleted: int = 0


def apply_draft(draft, match_ids, actor, *, confirm_moves: bool = False) -> ApplyOutcome:
    """Write the accepted ``match_ids`` of ``draft``; see the module docstring."""
    plan = draft.result.get("matches", {})
    wanted = [int(m) for m in match_ids if str(m) in plan]
    outcome = ApplyOutcome()
    if not wanted:
        return outcome
    moves = sum(len(plan[str(m)]["remove"]) for m in wanted)
    if moves and not confirm_moves:
        raise MovesNeedConfirmation(moves)

    with transaction.atomic(), actor_context(actor):
        lock_tournament(draft.tournament_id)
        matches = {
            m.pk: m
            for m in Match.objects.select_for_update(of=("self",))
            .filter(pk__in=wanted, stage__league__tournament_id=draft.tournament_id)
            .select_related(
                "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
            )
            .order_by("pk")
        }
        rows = {}
        for row in MatchReferee.objects.filter(match_id__in=matches).order_by("pk"):
            rows.setdefault(row.match_id, []).append(row)

        fresh = []
        for match_id in wanted:
            match = matches.get(match_id)
            entry = plan[str(match_id)]
            if match is None:
                outcome.refused.append((entry["code"], "The match no longer exists."))
            elif (
                match.status != Match.Status.SCHEDULED
                or match_fingerprint(match, rows.get(match_id, [])) != entry["fingerprint"]
            ):
                outcome.refused.append(
                    (entry["code"], "It changed since the plan. Run the plan again.")
                )
            else:
                fresh.append(match)
        if not fresh:
            return outcome

        referees = {
            r.pk: r
            for r in Referee.objects.filter(
                pk__in={a["referee"] for m in fresh for a in plan[str(m.pk)]["add"]}
            )
        }
        # Refusing a replacement keeps the original assignment. Recheck the remaining
        # moves against those retained assignments, including moves checked earlier.
        while fresh:
            state = _build_preload(fresh[0].stage, exclude_match_ids=[m.pk for m in fresh])
            for match in fresh:
                gone = set(plan[str(match.pk)]["remove"])
                for row in rows.get(match.pk, []):
                    if row.referee_id not in gone:
                        state.ref_occupancy.setdefault(row.referee_id, []).append(_span(match))

            accepted = []
            for match in fresh:
                entry = plan[str(match.pk)]
                duration = effective_match_duration(match)
                additions = [referees.get(add["referee"]) for add in entry["add"]]
                if any(
                    referee is None
                    or not _ref_eligible_for_slot(
                        referee,
                        match,
                        match.scheduled_start,
                        duration,
                        state,
                        avoid_own_events=True,
                    )
                    for referee in additions
                ):
                    outcome.refused.append(
                        (
                            entry["code"],
                            "A referee is no longer free or allowed for it. Re-run the plan.",
                        )
                    )
                    continue
                # Reserve additions only after the whole match passes its checks.
                for add in entry["add"]:
                    state.ref_occupancy.setdefault(add["referee"], []).append(_span(match))
                accepted.append(match)
            if len(accepted) == len(fresh):
                break
            fresh = accepted

        to_delete, to_create = [], []
        for match in fresh:
            entry = plan[str(match.pk)]
            gone = set(entry["remove"])
            to_delete += [r for r in rows.get(match.pk, []) if r.referee_id in gone]
            to_create += [
                MatchReferee(match=match, referee_id=a["referee"], role=a["role"])
                for a in entry["add"]
            ]
            outcome.applied.append(entry["code"])

        for row in to_delete:  # one at a time: the delete signal writes the audit entry
            row.delete()
        created = MatchReferee.objects.bulk_create(to_create)
        log_bulk(created, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
        changed = {r.match_id for r in to_delete} | {r.match_id for r in created}
        # ``version`` is an optimistic-lock counter, excluded from the audit trail.
        Match.objects.filter(pk__in=changed).update(version=F("version") + 1)
        outcome.created, outcome.deleted = len(created), len(to_delete)
    return outcome
