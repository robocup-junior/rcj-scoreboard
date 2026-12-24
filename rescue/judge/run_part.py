"""The ``run`` part of a judge page's bundle (:func:`rescue.judge.bundle.for_run`): the run, its team
and photos, the inspection gate, the stored draft, the signatures, the last result and the page's
endpoints. Shape::

    {"id", "reference", "team_name", "team_photo": url | None, "robot_photo": url | None, "round",
     "field", "scheduled_iso", "scheduled_label", "status", "locked", "disputed",
     "inspection": {"state": "passed" | "failed" | "missing" | "none", "message", "blocked", "url"},
     "draft": the stored log v2, "signatures": {"judge" | "captain": signature | None},
     "result": {"score", "raw_score", "time_seconds", "breakdown"} | None,
     "urls": {...}, "csrf", "now_ms"}
"""

from __future__ import annotations

import time

from django.urls import reverse

from core.models import tournament_tz
from core.notifications.planner import fmt_when
from core.roles import Cap
from inspection.models import Photo
from rescue.inspection_gate import KIND
from rescue.judge import flow, signing
from rescue.models import RescueRun
from rescue.run_writes import judge_locked
from rescue.team_notes import judge_notes

#: ``rescue:stage_run_judge_<name>`` of every endpoint of the judge pages, by the key the page reads.
ROUTES = {
    "start": "start",
    "scoring": "scoring",
    "review": "review",
    "map_png": "map_png",
    "draft": "draft",
    "preview": "preview",
    "advance": "advance",
    "no_show": "no_show",
    "sign": "sign",
    "unsign_captain": "unsign_captain",
    "submit": "submit",
}


def route(stage, run, name: str) -> str:
    league = stage.league
    return reverse(
        f"rescue:stage_run_judge_{name}",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def schedule_url(tournament) -> str:
    """My schedule, where the judge goes after a run."""
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


def urls(stage, run, caps) -> dict:
    league = stage.league
    out = {key: route(stage, run, name) for key, name in ROUTES.items()}
    if run.map_id:  # the picture changes with the map: a new url, no stale cache
        out["map_png"] += f"?v={int(run.map.updated_at.timestamp())}"
    out["schedule"] = schedule_url(league.tournament)
    out["run_page"] = (
        reverse(
            "rescue:stage_run",
            kwargs={
                "slug": league.tournament.slug,
                "abbrev": league.abbrev,
                "pk": stage.pk,
                "run_pk": run.pk,
            },
        )
        if Cap.SCHEDULE_VIEW in caps
        else None
    )
    return out


def photos(stage, run) -> tuple[str | None, str | None]:
    """The urls of the team's newest photo and of its newest robot photo (any slot), served by the
    judge pages themselves: the inspection photo route needs the right to inspect."""
    if not run.team_id:
        return None, None
    newest = Photo.objects.order_by("-created_at", "-pk")
    team = newest.filter(team_id=run.team_id).values_list("pk", flat=True).first()
    robot = newest.filter(robot__team_id=run.team_id).values_list("pk", flat=True).first()
    return (
        f"{route(stage, run, 'team_photo')}?v={team}" if team else None,
        f"{route(stage, run, 'robot_photo')}?v={robot}" if robot else None,
    )


def inspection(run, caps) -> dict:
    """The gate as the Start page shows it: ``passed``, ``failed`` (a failed or conditional
    inspection), ``missing`` (not inspected) or ``none`` (the league does not inspect)."""
    clearances = KIND.clearances([run])
    clearance = next(iter(clearances.values()), None)
    out = {"state": "none", "message": "", "blocked": False, "url": None}
    if clearance is None or clearance.mode is None or clearance.ignores:
        return out
    blocks = KIND.blocks([run], clearances=clearances).get(run.pk, [])
    if not blocks:
        return {**out, "state": "passed"}
    out.update(
        state="missing" if clearance.status in ("missing", "pregame") else "failed",
        message=clearance.message,
        blocked=any(b.blocked for b in blocks),
    )
    if Cap.INSPECTION_RECORD in caps:
        out["url"] = reverse(
            "inspection:team",
            kwargs={"slug": run.stage.league.tournament.slug, "team_pk": run.team_id},
        )
    return out


def build(stage, run, caps, csrf: str) -> dict:
    tournament = stage.league.tournament
    draft = flow.current(run)
    # The stored score of a finished run: what a locked run's Review shows, never a fresh one.
    result = flow.result_of(run, draft) if run.status in RescueRun.FINISHED_STATUSES else None
    signatures = signing.dump_all(run)
    team_photo, robot_photo = photos(stage, run)
    return {
        "id": run.pk,
        "reference": run.reference,
        "generation": draft.get("generation", 0),
        "team_name": run.team.name if run.team_id else "",
        "team_photo": team_photo,
        "robot_photo": robot_photo,
        "round": run.round.name if run.round_id else "",
        "field": run.field.name,
        "scheduled_iso": run.start_time.isoformat() if run.start_time else None,
        "scheduled_label": fmt_when(run.start_time, tournament_tz(tournament))
        if run.start_time
        else "",
        "status": run.status,
        "locked": judge_locked(run),
        "disputed": bool((signatures["captain"] or {}).get("agrees") is False),
        "inspection": inspection(run, caps),
        "draft": draft,
        "signatures": signatures,
        "result": result,
        "notes": [review.note for review in judge_notes(run)],
        "urls": urls(stage, run, caps),
        "csrf": csrf,
        "now_ms": int(time.time() * 1000),
    }
