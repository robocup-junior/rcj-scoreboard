"""Run the planner and store the proposal as a draft.

OR-Tools is imported only when a plan runs: a missing or broken install never stops the site
from booting, and the page does not pay for loading its native libraries (about a second, once
per worker).
"""

from __future__ import annotations

import importlib.util
import os
from contextlib import contextmanager

from django.conf import settings
from django.db import connection

from soccer.models import RefereePlanDraft
from soccer.refplan import model as planner
from soccer.refplan.snapshot import Snapshot, build_snapshot

#: First key of the Postgres advisory lock that allows one solve per tournament at a time.
ADVISORY_NAMESPACE = 382

#: Most matches one run takes. A solve has to fit in a request (gunicorn kills a worker after
#: 120 s), so a bigger scope is refused.
MAX_SCOPE_MATCHES = 200

#: Solver threads per run.
WORKERS = min(4, os.cpu_count() or 1)


class PlanTooBig(Exception):
    """The chosen day or stage has more matches than one run takes."""


class PlannerUnavailable(Exception):
    """The planner cannot run on this server; the text says why."""


def _load_failure(cause) -> str:
    return f"The solver library (OR-Tools) could not be loaded: {cause}"


def why_unavailable() -> str:
    """Why the planner cannot run here, for the host; empty when it can.

    A package that is there but broken shows up only when a plan runs (``PlannerUnavailable``).
    """
    if not settings.REFEREE_SOLVER_ENABLED:
        return "The referee planner is switched off on this server."
    if importlib.util.find_spec("ortools") is None:
        return _load_failure("No module named 'ortools'")
    return ""


class PlanBusy(Exception):
    """Another plan for this tournament is being calculated right now."""


@contextmanager
def one_solve_at_a_time(tournament_id: int):
    """``pg_try_advisory_lock`` around a solve, so two requests cannot tie up both workers.

    Session-level, released in ``finally``.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [ADVISORY_NAMESPACE, tournament_id])
        if not cursor.fetchone()[0]:
            raise PlanBusy("Another referee plan is being calculated. Try again in a moment.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [ADVISORY_NAMESPACE, tournament_id])


def _name(referee) -> str:
    return referee.person.full_name.strip()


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
        warnings.append(
            f"{snapshot.unrated} referee{'s have' if snapshot.unrated != 1 else ' has'} no "
            "experience level, so they count as newcomers."
        )
    return {
        "matches": matches,
        "referees": stats,
        "understaffed": [
            {"match": m, "code": snapshot.infos[m].code, "have": have, "need": need}
            for m, have, need in result.understaffed
        ],
        "moves": moves,
        "warnings": warnings,
    }


def run_plan(
    tournament,
    scope: dict,
    mode: str,
    *,
    actor=None,
):
    """Solve and save a draft; returns it.

    ``PlannerUnavailable`` when the solver does not load, ``PlanTooBig`` when the scope has more
    than ``MAX_SCOPE_MATCHES`` matches, ``PlanBusy`` when a solve is already running. The
    settings' time limit covers building the model as well as the search.
    """
    if reason := why_unavailable():
        raise PlannerUnavailable(reason)
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except Exception as exc:  # a broken shared library raises anything
        raise PlannerUnavailable(_load_failure(exc)) from exc
    snapshot = build_snapshot(tournament, scope, mode)
    if len(snapshot.input.matches) > MAX_SCOPE_MATCHES:
        raise PlanTooBig(
            f"That is {len(snapshot.input.matches)} matches; the planner takes up to "
            f"{MAX_SCOPE_MATCHES} in one run. Choose a single day or a smaller stage."
        )
    snapshot.input.workers = WORKERS
    with one_solve_at_a_time(tournament.pk):
        result = planner.plan(snapshot.input)
    draft = RefereePlanDraft.objects.create(
        tournament=tournament,
        created_by=actor if getattr(actor, "pk", None) else None,
        scope=scope,
        mode=mode,
        result=result_json(snapshot, result, mode) if result.found else {"matches": {}},
        solver_status=result.status,
    )
    keep = RefereePlanDraft.objects.filter(tournament=tournament).values_list("pk", flat=True)[
        : RefereePlanDraft.KEEP
    ]
    RefereePlanDraft.objects.filter(tournament=tournament).exclude(pk__in=list(keep)).delete()
    return draft
