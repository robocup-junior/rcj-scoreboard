"""Run the planner and store the proposal as a draft (#382 S4)."""

from __future__ import annotations

import os
from contextlib import contextmanager

from django.db import connection
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from soccer.models import RefereePlanDraft
from soccer.refplan import model as planner
from soccer.refplan.snapshot import Snapshot, build_snapshot

#: First key of the Postgres advisory lock that allows one solve per tournament at a time.
ADVISORY_NAMESPACE = 382


#: Most matches one run takes. A solve has to fit in a request (gunicorn kills a worker after
#: 30 s), so a bigger scope is refused until the #184 background worker can run it.
MAX_SCOPE_MATCHES = 200


class PlanTooBig(Exception):
    """The chosen day or stage has more matches than one run takes."""


class PlanBusy(Exception):
    """Another plan for this tournament is being calculated right now."""


@contextmanager
def one_solve_at_a_time(tournament_id: int):
    """``pg_try_advisory_lock`` around a solve, so two requests cannot tie up both workers.

    Session-level, released in ``finally``; a no-op on SQLite, which has one writer anyway.
    """
    if connection.vendor != "postgresql":
        yield
        return
    with connection.cursor() as cursor:
        sql = "SELECT pg_try_advisory_lock(%s, %s)"  # not translated
        cursor.execute(sql, [ADVISORY_NAMESPACE, tournament_id])
        if not cursor.fetchone()[0]:
            raise PlanBusy(_("Another referee plan is being calculated. Try again in a moment."))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            sql = "SELECT pg_advisory_unlock(%s, %s)"  # not translated
            cursor.execute(sql, [ADVISORY_NAMESPACE, tournament_id])


def _name(referee) -> str:
    return referee.person.full_name.strip()


def unrated_warning(n: int) -> str:
    return ngettext(
        "%(n)s referee has no experience level, so they count as newcomers.",
        "%(n)s referees have no experience level, so they count as newcomers.",
        n,
    ) % {"n": n}


def result_json(snapshot: Snapshot, result: planner.PlanResult, mode: str) -> dict:
    """The draft's ``result``: per match what is there, what is proposed and what changes."""
    matches = {}
    referees = snapshot.referees
    understaffed = {m: (have, need) for m, have, need in result.understaffed}
    moves = 0
    for match_id, info in snapshot.infos.items():
        current = {row["referee"]: row for row in info.current}
        proposed = dict(result.assignments.get(match_id, []))
        # "Fill gaps" never touches an assigned referee, whatever the model returned.
        added = sorted(set(proposed) - set(current))
        removed = sorted(
            ref
            for ref in set(current) - set(proposed)
            if not current[ref]["kept"] and mode == RefereePlanDraft.Mode.REPLAN
        )
        moves += len(removed)
        matches[str(match_id)] = {
            "code": info.code,
            "start": info.start.isoformat(),
            "importance": round(info.importance, 3),
            "why": info.why,
            "fingerprint": info.fingerprint,
            "current": [
                {
                    "referee": ref,
                    "name": _name(referees[ref]) if ref in referees else str(ref),
                    "role": row["role"],
                    "pinned": row["pinned"],
                }
                for ref, row in sorted(current.items())
            ],
            "proposed": [
                {"referee": ref, "name": _name(referees[ref]), "role": role}
                for ref, role in sorted(proposed.items())
            ],
            "add": [{"referee": ref, "role": proposed[ref]} for ref in added],
            "remove": removed,
            "short": list(understaffed[match_id]) if match_id in understaffed else None,
        }
    stats = {}
    for ref_id, ref in referees.items():
        stats[str(ref_id)] = {
            "name": _name(ref),
            "grade": None if ref.experience_level is None else str(ref.experience_level),
            "matches": result.counts.get(ref_id, 0),
        }
    warnings = []
    if snapshot.unrated:
        with translation.override("en"):  # stored; the preview words ``unrated`` itself
            warnings.append(unrated_warning(snapshot.unrated))
    return {
        "matches": matches,
        "referees": stats,
        "understaffed": [
            {"match": m, "code": snapshot.infos[m].code, "have": have, "need": need}
            for m, have, need in result.understaffed
        ],
        "moves": moves,
        "unrated": snapshot.unrated,
        "warnings": warnings,
        "objective": result.objective,
        "seconds": round(result.seconds, 2),
    }


def run_plan(
    tournament,
    scope: dict,
    mode: str,
    *,
    actor=None,
    workers: int | None = None,
    deterministic_limit: float | None = None,
):
    """Solve and save a draft; returns it. ``PlanBusy`` when a solve is already running.

    ``PlanTooBig`` when the scope has more than ``MAX_SCOPE_MATCHES`` matches. The settings'
    time limit covers building the model as well as the search.
    """
    snapshot = build_snapshot(tournament, scope, mode)
    if len(snapshot.input.matches) > MAX_SCOPE_MATCHES:
        raise PlanTooBig(
            _(
                "That is %(n)s matches; the planner takes up to %(max)s in one run. Choose a "
                "single day or a smaller stage."
            )
            % {"n": len(snapshot.input.matches), "max": MAX_SCOPE_MATCHES}
        )
    snapshot.input.deterministic_limit = deterministic_limit
    snapshot.input.workers = workers if workers is not None else min(4, os.cpu_count() or 1)
    with one_solve_at_a_time(tournament.pk):
        result = planner.plan(snapshot.input)
    draft = RefereePlanDraft.objects.create(
        tournament=tournament,
        created_by=actor if getattr(actor, "pk", None) else None,
        scope=scope,
        mode=mode,
        input_fingerprint=snapshot.fingerprint,
        result=result_json(snapshot, result, mode) if result.found else {"matches": {}},
        solver_status=result.status,
    )
    keep = RefereePlanDraft.objects.filter(tournament=tournament).values_list("pk", flat=True)[
        : RefereePlanDraft.KEEP
    ]
    RefereePlanDraft.objects.filter(tournament=tournament).exclude(pk__in=list(keep)).delete()
    return draft
