"""Soccer's calendar writes (#553): moving, unplacing and shifting matches, registered with
``core.calendar.feed`` as the ``"match"`` mover the calendar's endpoints dispatch to.

A move is evaluated with the schedule checks (``soccer.calendar.moves``) and written by
``change_schedule``; a shift goes through the ripple (``soccer.schedule.ripple``). Nothing is refused for
a soft or hard clash: the answer is ``409`` with ``needs_confirm`` and the client asks again with
the confirmation.
"""

from __future__ import annotations

import datetime
import zoneinfo

from django.db import transaction
from django.http import Http404

from core.archive import lock_tournament
from core.calendar.api_replies import (
    BadRequest,
    accepted_keys,
    ask_confirm,
    json_reply,
    read_confirm,
    refuse,
    strong_confirmed,
)
from core.calendar.feed import Mover, register_mover
from core.concurrency import check_token
from core.mixins import archived_response
from core.models import Field
from core.roles import Cap
from soccer import importance as match_importance
from soccer.calendar import moves as calendar_moves
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.schedule import warnings as registry
from soccer.schedule.changes import (
    KEEP_SLOT,
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
    resolve_match,
)
from soccer.schedule.timing import league_slot


def move(api, request, body):
    """Move one match to a table and start (``schedule.edit`` in its league). ``length`` also
    sets its own slot length: minutes in 5-minute steps (the match panel's Length box), or
    ``"league"`` for the league's slot length again."""
    match = _match(api, body.get("match"))
    if not _may_move(api, match):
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
    length = _length(body)
    changes = [ScheduleChange(match, version, start, table, duration=length)]
    # A longer slot that runs into the next match on the table is no swap: drop the swap hint.
    resized = length is not KEEP_SLOT and start == match.scheduled_start and table == match.field
    verdict = calendar_moves.evaluate(
        changes, confirmed_kinds=confirm["kinds"], swap_hint=not resized
    )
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
    return json_reply({"ok": True, "message": _moved_message(match, length, resized)})


def _length(body):
    """The ``length`` of a move body as a ``ScheduleChange.duration``."""
    if "length" not in body:
        return KEEP_SLOT
    raw = body["length"]
    if raw == "league":
        return None
    if type(raw) is not int or raw < 5 or raw > 1440 or raw % 5:
        raise BadRequest("Give the match's length in 5-minute steps.")
    return datetime.timedelta(minutes=raw)


def _moved_message(match, length, resized) -> str:
    if length is KEEP_SLOT:
        return f"Moved {match.code}."
    if length is None:
        minutes = int(league_slot(match.stage.league).total_seconds() // 60)
        tail = f"uses the league slot length ({minutes} min)"
    else:
        tail = f"takes {int(length.total_seconds() // 60)} min"
    return f"{match.code} {tail}." if resized else f"Moved {match.code}; it {tail}."


def unplace(api, request, body):
    """Take one match off the calendar: dropping it back on the fixtures box. A match of another
    stage than the one the page works on is faded there, so it asks first."""
    match = _match(api, body.get("match"))
    if not _may_move(api, match):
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


def _version(body) -> int:
    version = body.get("version")
    if not isinstance(version, int):
        raise BadRequest("Name the match's version.")
    return version


def set_importance(api, request, body):
    """The match panel's Important value (``importance``: ``""`` works it out again,
    ``"normal"``, ``"important"``). The choice the match already shows keeps its value, so a
    finer value set elsewhere stays."""
    match = _match(api, body.get("match"))
    if not _may_move(api, match):
        return json_reply({"error": "You may not change this match."}, 403)
    version = _version(body)
    choice = body.get("importance")
    if not isinstance(choice, str) or choice not in dict(match_importance.CHOICES):
        raise BadRequest("Choose Automatic, Normal or Important.")
    check_token(match, version)
    with transaction.atomic():
        lock_tournament(api.tournament.pk)
        match = Match.objects.select_for_update().get(pk=match.pk)
        check_token(match, version)  # it changed between the first check and the lock
        value = match_importance.chosen_value(choice, match.importance_override)
        if value != match.importance_override:
            match.importance_override = value
            match.save(update_fields=["importance_override"])  # audited (auditlog)
    label = dict(match_importance.CHOICES)[choice]
    return json_reply({"ok": True, "message": f"{match.code}: Important is {label}."})


def resolve(api, request, body):
    """Schedule automatically, for one match: the scheduler picks its time, field and referees;
    every other match keeps its slot. Its warnings ask first, with the proposal named."""
    match = _match(api, body.get("match"))
    if not _may_move(api, match):
        return json_reply({"error": "You may not move this match."}, 403)
    if Cap.REFEREES_MANAGE not in api.staff.caps(match.stage.league):
        # It replaces the referees as well as the time and field.
        return json_reply(
            {"error": "Scheduling automatically also assigns referees, which you may not do."},
            403,
        )
    version = _version(body)
    check_token(match, version)
    confirm = read_confirm(body)
    # As the form's buttons did (``registry.confirmed_from_post``): only the stronger
    # confirmation covers red kinds.
    allowed = registry.CONFIRMABLE_KINDS if confirm["strong"] else registry.AMBER_KINDS
    tz = zoneinfo.ZoneInfo(api.tournament.timezone)
    try:
        resolve_match(
            match, version=version, actor=request.user, confirmed_kinds=confirm["kinds"] & allowed
        )
    except ScheduleChangeError as exc:
        if exc.needs_confirm:
            return ask_confirm(
                [_proposal(exc.proposed_placement, tz), *exc.errors],
                strong=exc.level == registry.RED,
                kinds=exc.confirm_kinds,
            )
        return refuse(exc.errors, stale=exc.stale)
    match.refresh_from_db()
    return json_reply(
        {"ok": True, "message": f"Scheduled {match.code} automatically: {_slot(match, tz)}."}
    )


def _slot(match, tz) -> str:
    return f"{match.scheduled_start.astimezone(tz):%a %-d %b %H:%M}, {match.field.name}"


def _proposal(placement, tz) -> str:
    """The slot Schedule automatically found, as the conflict notice names it."""
    referees = ", ".join(
        f"{referee.person.full_name} ({role})" for referee, role in placement.assignments
    )
    return (
        f"Proposed: {placement.start.astimezone(tz):%a %-d %b %H:%M}, {placement.field.name}"
        + (f"; referees {referees}" if referees else "")
        + "."
    )


def shift(api, request, body, minutes):
    """Move the selected matches of one stage together by ``minutes``. The ripple says what the
    shift collides with: ``preview`` answers per match for the drag, the first real call asks,
    the confirmed one writes through ``change_schedule`` with the problems the user saw accepted.
    A red level (a team in two places, a played match) needs the stronger confirmation."""
    from soccer.schedule import ripple

    rows = body.get("matches")
    if not isinstance(rows, list) or not rows:
        raise BadRequest("Select one or more matches.")
    selection = {}
    matches = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get("version")) is not int:
            raise BadRequest("Send each match with its version.")
        match = _match(api, row.get("id"))
        if match.pk in selection:
            raise BadRequest("Each match only once.")
        if not _may_move(api, match):
            return json_reply({"error": f"You may not move {match.code}."}, 403)
        check_token(match, row["version"])
        selection[match.pk] = row["version"]
        matches.append(match)
    stages = {m.stage_id for m in matches}
    if len(stages) != 1:
        raise BadRequest("Select matches of one stage.")
    stage = matches[0].stage

    def allowed(match):
        # Pulled along only within the shifted stage: the shift moves the matches of one stage.
        return match.stage_id == stage.pk and ripple.movable(match) and _may_move(api, match)

    if body.get("preview") and body.get("expand"):
        # "Move the colliding matches too": the ripple page's expand, for the calendar's preview.
        selection, result = ripple.expand(stage, selection, minutes, allowed=allowed)
    else:
        result = ripple.preview(stage, selection, minutes)
    if result.errors:
        return refuse(result.errors, stale=False)
    if body.get("preview"):
        codes = {move.match.pk: move.match.code for move in result.moves}
        return json_reply(
            {
                "ok": True,
                "levels": _levels_by_match(result),
                # The shift as previewed (``expand`` adds to it) and what it could still pull in.
                "matches": [
                    {"id": pk, "version": v, "code": codes.get(pk, "")}
                    for pk, v in selection.items()
                ],
                "pullable": [m.pk for m in result.pullable if m.pk not in selection and allowed(m)],
                "warnings": [f"{c.match.code}: {c.message}" for c in result.collisions],
                "collisions": _collision_rows(result, selection, allowed),
            }
        )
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
    except ripple.PreviewExpired:
        # The held plan is older than ten minutes: the current one is asked about again.
        return _ask_shift(
            result, minutes, api.tournament.timezone, published, note=ripple.EXPIRED_NOTE
        )
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
    try:
        current = ripple.load_token(result.token)
        if data["t"] != api.tournament.pk:
            raise ScheduleChangeError(["The selected shift changed. Preview it again."], stale=True)
        accepted = {tuple(pair) for pair in data["accepted"]}
        if (
            data["moves"] != current["moves"]
            or "warnings" not in data
            or {tuple(row) for row in current["warnings"]}
            - {tuple(row) for row in data["warnings"]}
            or {tuple(pair) for pair in current["accepted"]} - accepted
            or set(dict(current["watched"])) - set(dict(data["watched"]))
            or (current.get("confirm_grid") and not data.get("confirm_grid"))
        ):
            # Not the plan that was confirmed: the current one is shown, with its warnings.
            return _ask_shift(
                result, minutes, api.tournament.timezone, published, note=ripple.CHANGED_NOTE
            )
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


def _collision_rows(result, selection, allowed) -> list[dict]:
    """The ripple per moved match and kind, for the preview's choice: ``pull`` when the match in
    the way may be shifted too, otherwise the collision can only be left flagged."""
    return [
        {
            "match": c.match.pk,
            "code": c.match.code,
            "kind": c.kind,
            "name": registry.name(c.kind),
            "level": registry.level_of([c.kind]) or registry.AMBER,
            "message": c.message,
            "other": (
                {"id": c.other.pk, "code": c.other.code, "version": c.other.version}
                if c.other is not None
                else None
            ),
            "pull": c.other is not None and c.other.pk not in selection and allowed(c.other),
        }
        for c in result.collisions
    ]


def _ask_shift(result, minutes, tz_name, published=0, note=None):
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
            # Why the plan is asked about again (expired, changed): a notice, not a clash.
            "note": note,
            "published": published,
            "token": result.token,
        },
        409,
    )


def _match(api, raw) -> Match:
    if not str(raw).isdigit():
        raise BadRequest("Name a match.")
    match = (
        Match.objects.filter(pk=int(raw), stage__league__tournament=api.tournament, is_bye=False)
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "stage_round",
            "home_team",
            "away_team",
            "field",
        )
        .prefetch_related("match_referees__referee")
        .first()
    )
    if match is None:
        raise Http404
    return match


def _may_move(api, match) -> bool:
    return Cap.SCHEDULE_EDIT in api.staff.caps(match.stage.league) and match.is_reschedulable


def marks(api, request, days, minutes_from, minutes_to):
    """Amber, red and swap marks for the match being dragged."""
    match = _match(api, request.GET.get("id", ""))
    if not _may_move(api, match) or match.stage.league.league_type != "soccer":
        return json_reply({"error": "You may not move this match."}, 403)
    return json_reply(
        calendar_moves.move_marks(
            match,
            days,
            movable_other=lambda other: _may_move(api, other),
            minutes_from=minutes_from,
            minutes_to=minutes_to,
        )
    )


def swap(api, request, body):
    """Swap the slots of two matches in one audited operation. It always asks first."""
    a, b = _match(api, body.get("a")), _match(api, body.get("b"))
    for match in (a, b):
        if not _may_move(api, match):
            return json_reply({"error": f"You may not move {match.code}."}, 403)
    versions = body.get("versions")
    if (
        not isinstance(versions, dict)
        or type(versions.get("a")) is not int
        or type(versions.get("b")) is not int
    ):
        raise BadRequest("Name both matches' versions.")
    check_token(a, versions["a"])
    check_token(b, versions["b"])
    confirm = read_confirm(body)
    try:
        calendar_moves.swap_match_slots_check(a, b)
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
    changes = calendar_moves.swap_changes(a, b)
    verdict = calendar_moves.evaluate(changes, confirmed_kinds=confirm["kinds"])
    if verdict.refused:
        return refuse(verdict.refused, stale=verdict.stale)
    faded = bool(body.get("faded")) and not confirm["faded"]
    if (
        not confirm["swap"]
        or (verdict.hard and not strong_confirmed(verdict, confirm))
        or verdict.soft
        or faded
    ):
        tz = zoneinfo.ZoneInfo(api.tournament.timezone)

        def when(match):
            return f"{match.scheduled_start.astimezone(tz):%H:%M}"

        lines = [
            f"{a.code} and {b.code} swap slots: {b.code} goes to {a.field} "
            f"{when(a)}, {a.code} to {b.field} {when(b)}."
        ]
        if faded:
            lines.append(
                "One of these matches is not what you are working on here. "
                "It is only shown faded as context."
            )
        return ask_confirm(
            lines + verdict.hard + verdict.soft,
            strong=bool(verdict.hard),
            kinds=verdict.soft_kinds | confirm["kinds"],
            faded=bool(body.get("faded")),
            swap=True,
            accepted=accepted_keys(verdict),
        )
    try:
        calendar_moves.commit(
            changes, verdict, actor=request.user, confirmed_kinds=confirm["kinds"], swap=(a, b)
        )
    except ScheduleChangeError as exc:
        if exc.needs_confirm:
            return ask_confirm(exc.errors, kinds=exc.confirm_kinds, swap=True)
        return refuse(exc.errors, stale=exc.stale)
    return json_reply({"ok": True, "message": f"Swapped {a.code} and {b.code}."})


def _int(raw):
    return int(raw) if str(raw).isdigit() else None


def _swap_row(row) -> dict:
    return {"id": row.match.pk, "code": row.match.code, "messages": row.messages}


def move_column(api, request, body):
    """Move matches to another table, the regular gesture (P-C12; CAL-13 b, CAL-14 b, K-7).

    ``{target, matches: [ids]}`` (select them and drag them to another column) or
    ``{target, source, since}`` (a table is out from ``since`` on: every match left on it moves,
    or none does), with ``move_hours`` (the table's hours from ``since`` on go to the target too;
    the older ``availability`` still works), ``confirm`` (match ids whose warnings were accepted)
    and ``preview`` (judge and roll back). Anyone who may change a league's schedule moves its
    matches; the fields capability grants the move for that table's matches; the tables'
    playing times follow only for someone who may change them."""
    from core.views.calendar import may_write_field
    from core.visibility import Visibility
    from soccer.schedule.table_swap import TableSwapError, remaining_matches, run_move, run_swap

    tournament, staff = api.tournament, api.staff
    soccer_fields = tournament.fields.filter(group=Field.Group.SOCCER)
    target = soccer_fields.filter(pk=_int(body.get("target"))).first()
    if target is None:
        raise BadRequest("Choose the field to move to.")
    confirm = [int(i) for i in body.get("confirm", []) if str(i).isdigit()]
    apply = not body.get("preview")
    source_pk = None

    def allowed(match):
        caps = staff.caps(match.stage.league)
        if Cap.SCHEDULE_EDIT in caps:
            return True
        return Cap.TOURNAMENT_FIELDS_MANAGE in caps and match.field_id == source_pk

    try:
        if body.get("matches"):
            ids = [int(i) for i in body["matches"] if str(i).isdigit()]
            matches = list(
                Match.objects.filter(pk__in=ids, stage__league__tournament=tournament)
                .select_related("stage__league", "field")
                .order_by("scheduled_start", "pk")
            )
            if apply:
                api.check_items(body, match=[m for m in matches if allowed(m)])
            plan = run_move(
                tournament,
                matches,
                target,
                confirm_pks=confirm,
                actor=request.user,
                apply=apply,
                allowed=allowed,
            )
        else:
            source = soccer_fields.filter(pk=_int(body.get("source"))).first()
            if source is None:
                raise BadRequest("Choose the field that is out.")
            source_pk = source.pk
            since = api.local_time(body.get("since"))
            if apply:
                # Exactly what moves (the move leaves cancelled, forfeited and played
                # matches), and only what this caller's calendar carries a token for:
                # internal matches of leagues the caller cannot edit are not in the dataset.
                shown = []
                for m in remaining_matches(tournament, source, since):
                    caps = staff.caps(m.stage.league)
                    hidden = m.visibility == Visibility.INTERNAL and Cap.SCHEDULE_EDIT not in caps
                    if allowed(m) and Cap.SCHEDULE_VIEW in caps and not hidden:
                        shown.append(m)
                api.check_items(body, match=shown)
            plan = run_swap(
                tournament,
                source,
                target,
                since,
                mode="move" if body.get("move_hours") else body.get("availability", "none"),
                confirm_pks=confirm,
                actor=request.user,
                apply=apply,
                allowed=allowed,
                may_change_availability=may_write_field(staff, source, tournament)
                and may_write_field(staff, target, tournament),
            )
    except TableSwapError as exc:
        if "archived" in str(exc).lower():
            return archived_response(request, tournament)
        raise BadRequest(str(exc)) from exc
    return json_reply(
        {
            "ok": True,
            "applied": plan.applied,
            "target": target.name,
            "availability": plan.availability,
            "moved": [_swap_row(r) for r in plan.of("moved")],
            "confirm": [_swap_row(r) for r in plan.of("confirm")],
            "refused": [_swap_row(r) for r in plan.of("refused")],
        }
    )


def publish_rows(api, ids) -> list:
    """The matches of ``ids`` the caller may publish (``schedule.edit`` in their league)."""
    rows = Match.objects.filter(pk__in=ids, stage__league__tournament=api.tournament)
    return [
        m
        for m in rows.select_related("stage__league")
        if Cap.SCHEDULE_EDIT in api.staff.caps(m.stage.league)
    ]


def publish(api, rows, verb, actor):
    result = publishing.set_visibility(api.tournament, [m.pk for m in rows], verb, actor=actor)
    return result.changed, result.skipped, result.changed_ids


def placeholders(api, rows, hide, actor) -> int:
    return publishing.set_hide_placeholders(api.tournament, [m.pk for m in rows], hide, actor=actor)


register_mover(
    "match",
    Mover(
        move=move,
        unplace=unplace,
        shift=shift,
        marks=marks,
        swap=swap,
        move_column=move_column,
        publish_rows=publish_rows,
        publish=publish,
        placeholders=placeholders,
        importance=set_importance,
        importance_choices=tuple(match_importance.CHOICES),
        resolve=resolve,
    ),
)
