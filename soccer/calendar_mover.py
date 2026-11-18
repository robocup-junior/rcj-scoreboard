"""Soccer's calendar writes (#553): moving, unplacing and shifting matches, registered with
``core.calendar_feed`` as the ``"match"`` mover the calendar's endpoints dispatch to.

A move is evaluated with the schedule checks (``soccer.calendar_moves``) and written by
``change_schedule``; a shift goes through the ripple (``soccer.ripple``). Nothing is refused for
a soft or hard clash: the answer is ``409`` with ``needs_confirm`` and the client asks again with
the confirmation.
"""

from __future__ import annotations

import datetime
import zoneinfo

from core.calendar_feed import Mover, register_mover
from core.concurrency import check_token
from core.models import Field
from core.views.calendar_api import (
    BadRequest,
    accepted_keys,
    ask_confirm,
    json_reply,
    read_confirm,
    refuse,
    strong_confirmed,
)
from soccer import calendar_moves
from soccer import warnings as registry
from soccer.schedule_changes import ScheduleChange, ScheduleChangeError, change_schedule


def move(api, request, body):
    """Move one match to a table and start (``schedule.edit`` in its league)."""
    match = api.match(body.get("match"))
    if not api.may_move(match):
        return json_reply({"error": "You may not move this match."}, 403)
    start = api.local_time(body.get("start"))
    table = Field.objects.filter(
        pk=str(body.get("table", "")), tournament=api.tournament, group=Field.Group.SOCCER
    )
    table = table.first() if str(body.get("table", "")).isdigit() else None
    version = body.get("version")
    if table is None or not isinstance(version, int):
        raise BadRequest("Name a field and the match's version.")
    check_token(match, version)
    confirm = read_confirm(body)
    stage_hint = body.get("stage")
    faded = bool(body.get("faded")) or (
        isinstance(stage_hint, int) and stage_hint != match.stage_id
    )
    changes = [ScheduleChange(match, version, start, table)]
    verdict = calendar_moves.evaluate(changes, confirmed_kinds=confirm["kinds"])
    if verdict.refused:
        return refuse(verdict.refused, stale=verdict.stale)
    lines = []
    need_faded = faded and not confirm["faded"]
    if need_faded:
        lines.append(
            f"{match.code} belongs to {match.stage.league.abbrev} {match.stage.name}, which "
            "is not what you are working on here. It is only shown faded as context."
        )
    need_strong = bool(verdict.hard) and not strong_confirmed(verdict, confirm)
    if need_faded or need_strong or verdict.soft:
        return ask_confirm(
            lines + verdict.hard + verdict.soft,
            strong=bool(verdict.hard),
            kinds=verdict.soft_kinds | confirm["kinds"],
            faded=faded,
            accepted=accepted_keys(verdict),
        )
    try:
        calendar_moves.commit(
            changes, verdict, actor=request.user, confirmed_kinds=confirm["kinds"]
        )
    except ScheduleChangeError as exc:
        if exc.needs_confirm:
            return ask_confirm(exc.errors, kinds=exc.confirm_kinds, faded=faded)
        return refuse(exc.errors, stale=exc.stale)
    return json_reply({"ok": True, "message": f"Moved {match.code}."})


def unplace(api, request, body):
    """Take one match off the calendar: dropping it back on the fixtures box. A match of another
    stage than the one the page works on is faded there, so it asks first."""
    match = api.match(body.get("match"))
    if not api.may_move(match):
        return json_reply({"error": "You may not move this match."}, 403)
    version = body.get("version")
    if not isinstance(version, int):
        raise BadRequest("Name the match's version.")
    check_token(match, version)
    stage_hint = body.get("stage")
    faded = isinstance(stage_hint, int) and stage_hint != match.stage_id
    confirm = read_confirm(body)
    assigned = calendar_moves.referee_count(match)
    played = match.is_played
    lines = []
    if faded and not confirm["faded"]:
        lines.append(
            f"{match.code} belongs to {match.stage.league.abbrev} {match.stage.name}, "
            "which is not what you are working on here. Take it off the calendar?"
        )
    if played and registry.PLAYED_MATCH not in confirm["kinds"]:
        lines.append(f"{match.code}: {registry.sentence(registry.PLAYED_MATCH)}")
    if assigned and confirm["referees"] != assigned:
        lines.append(
            calendar_moves.removes_referees_sentence(
                match, assigned, zoneinfo.ZoneInfo(api.tournament.timezone)
            )
        )
    if lines:
        return ask_confirm(
            lines,
            strong=played and registry.PLAYED_MATCH not in confirm["kinds"],
            kinds=[registry.PLAYED_MATCH] if played else [],
            faded=faded,
            referees=assigned,
        )
    try:
        calendar_moves.unplace_match(
            match,
            version,
            actor=request.user,
            confirmed_referees=confirm["referees"],
            confirmed_played=played,
        )
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
    return json_reply({"ok": True, "message": f"{match.code} is unscheduled."})


def shift(api, request, body, minutes):
    """Move the selected matches of one stage together by ``minutes``. The ripple says what the
    shift collides with: ``preview`` answers per match for the drag, the first real call asks,
    the confirmed one writes through ``change_schedule`` with the problems the user saw accepted.
    A red level (a team in two places, a played match) needs the stronger confirmation."""
    from soccer import ripple

    rows = body.get("matches")
    if not isinstance(rows, list) or not rows:
        raise BadRequest("Select one or more matches.")
    selection = {}
    matches = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get("version")) is not int:
            raise BadRequest("Send each match with its version.")
        match = api.match(row.get("id"))
        if match.pk in selection:
            raise BadRequest("Each match only once.")
        if not api.may_move(match):
            return json_reply({"error": f"You may not move {match.code}."}, 403)
        check_token(match, row["version"])
        selection[match.pk] = row["version"]
        matches.append(match)
    stages = {m.stage_id for m in matches}
    if len(stages) != 1:
        raise BadRequest("Select matches of one stage.")
    stage = matches[0].stage
    result = ripple.preview(stage, selection, minutes)
    if result.errors:
        return refuse(result.errors, stale=False)
    if body.get("preview"):
        return json_reply({"ok": True, "levels": _levels_by_match(result)})
    raw = body.get("confirm")
    raw = raw if isinstance(raw, dict) else {}
    # A move of published matches requires an explicit acknowledgement as well as
    # the signed preview token that records the warnings the user accepted.
    published = sum(1 for m in matches if m.is_published)
    if (
        not raw.get("shift")
        or not isinstance(raw.get("token"), str)
        or not raw["token"]
        or (result.level == registry.RED and not raw.get("strong"))
        or (published and not raw.get("published"))
    ):
        return _ask_shift(result, minutes, api.tournament.timezone, published)
    try:
        data = ripple.load_token(raw["token"])
        current = ripple.load_token(result.token)
        if data["t"] != api.tournament.pk or data["moves"] != current["moves"]:
            raise ScheduleChangeError(["The selected shift changed. Preview it again."], stale=True)
        accepted = {tuple(pair) for pair in data["accepted"]}
        if (
            "warnings" not in data
            or {tuple(row) for row in current["warnings"]}
            - {tuple(row) for row in data["warnings"]}
            or {tuple(pair) for pair in current["accepted"]} - accepted
            or set(dict(current["watched"])) - set(dict(data["watched"]))
            or (current.get("confirm_grid") and not data.get("confirm_grid"))
        ):
            return _ask_shift(result, minutes, api.tournament.timezone, published)
        changes = [
            ScheduleChange(m, selection[m.pk], datetime.datetime.fromisoformat(start), m.field)
            for m in matches
            for pk, _version, start, _field in data["moves"]
            if pk == m.pk
        ]
        change_schedule(
            changes,
            actor=request.user,
            accepted_problems={(pk, kind) for pk, kind in data["accepted"]},
            expected_versions=dict(data["watched"]),
            check_grid=True,
            confirm_grid=data.get("confirm_grid", False),
        )
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
    count = len(changes)
    return json_reply(
        {
            "ok": True,
            "message": f"Moved {count} match{'es' if count != 1 else ''} by {minutes} minutes.",
        }
    )


def _levels_by_match(result) -> dict[str, str]:
    """``{match pk: "ok" | "amber" | "red"}`` for the drag preview."""
    levels = {m.match.pk: "ok" for m in result.moves}
    for c in result.collisions:
        got = registry.level_of([c.kind]) or "amber"
        if levels[c.match.pk] != "red":
            levels[c.match.pk] = "red" if got == registry.RED else "amber"
    return {str(pk): level for pk, level in levels.items()}


def _ask_shift(result, minutes, tz_name, published=0):
    tz = zoneinfo.ZoneInfo(tz_name)
    first = min(result.moves, key=lambda m: m.old_start)
    old, new = first.old_start.astimezone(tz), first.new_start.astimezone(tz)
    count = len(result.moves)
    warnings = [f"{c.match.code}: {c.message}" for c in result.collisions]
    head = (
        f"Move {count} match{'es' if count != 1 else ''}: {old:%a %H:%M} → {new:%a %H:%M}"
        if old.date() != new.date()
        else f"Move {count} match{'es' if count != 1 else ''}: {old:%a %H:%M} → {new:%H:%M}"
    )
    if warnings:
        head += f" · {len(warnings)} warning{'s' if len(warnings) != 1 else ''}"
    strong = result.level == registry.RED
    return json_reply(
        {
            "needs_confirm": True,
            "shift": True,
            "strong": strong,
            "head": head,
            "warnings": warnings,
            "published": published,
            "token": result.token,
        },
        409,
    )


register_mover("match", Mover(move=move, unplace=unplace, shift=shift))
