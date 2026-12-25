"""Soccer's calendar writes: moving, unplacing and shifting matches,
the ``Mover`` the calendar's endpoints dispatch to (``core.calendar.feed``).

A move is evaluated with the schedule checks (``soccer.calendar.moves``) and written by
``change_schedule``; a shift goes through the ripple (``soccer.schedule.ripple``). Nothing is refused for
a soft or hard clash: the answer is ``409`` with ``needs_confirm`` and the client asks again with
the confirmation.
"""

from __future__ import annotations

import datetime

from django.db import transaction

from core.archive import lock_tournament
from core.calendar.api_replies import (
    BadRequest,
    accepted_keys,
    ask_confirm,
    ask_shift,
    json_reply,
    read_confirm,
    refuse,
    strong_confirmed,
)
from core.calendar.feed import Mover
from core.concurrency import check_token
from core.ids import parse_pk, parse_pks
from core.mixins import archived_response
from core.models import Field, tournament_tz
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
    swap_changes,
)
from soccer.schedule.timing import league_slot


def _faded(body, match) -> bool:
    """The match is of another stage than the one the page works on, so it is faded there."""
    stage_hint = body.get("stage")
    return isinstance(stage_hint, int) and stage_hint != match.stage_id


def move(api, body, match):
    """Move one match to a table and start (``schedule.edit`` in its league). ``length`` also
    sets its own slot length: minutes in 5-minute steps (the match panel's Length box), or
    ``"league"`` for the league's slot length again."""
    start = api.local_time(body.get("start"))
    table = Field.objects.filter(
        pk=parse_pk(body.get("table")), tournament=api.tournament, group=Field.Group.SOCCER
    ).first()
    if table is None:
        raise BadRequest("Name a field and the match's version.")
    confirm = read_confirm(body)
    faded = bool(body.get("faded")) or _faded(body, match)
    length = _length(body)
    changes = [ScheduleChange(match, match.version, start, table, duration=length)]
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
        # The accepted problems come from the verdict computed here, never from the request.
        change_schedule(
            changes,
            actor=api.request.user,
            confirmed_kinds=confirm["kinds"],
            accepted_problems=verdict.accepted,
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


def unplace(api, body, match):
    """Take one match off the calendar: dropping it back on the fixtures box. A faded match
    asks first."""
    faded = _faded(body, match)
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
            calendar_moves.removes_referees_sentence(match, assigned, tournament_tz(api.tournament))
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
            match.version,
            actor=api.request.user,
            confirmed_referees=confirm["referees"],
            confirmed_played=played,
        )
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
    return json_reply({"ok": True, "message": f"{match.code} is unscheduled."})


def set_importance(api, body, match):
    """The match panel's Important value (``importance``: ``""`` works it out again,
    ``"normal"``, ``"important"``). The choice the match already shows keeps its value, so a
    finer value set elsewhere stays."""
    choice = body.get("importance")
    if not isinstance(choice, str) or choice not in dict(match_importance.CHOICES):
        raise BadRequest("Choose Automatic, Normal or Important.")
    version = match.version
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


def resolve(api, body, match):
    """Schedule automatically, for one match: the scheduler picks its time, field and referees;
    every other match keeps its slot. Its warnings ask first, with the proposal named."""
    if Cap.REFEREES_MANAGE not in api.staff.caps(match.stage.league):
        # It replaces the referees as well as the time and field.
        return json_reply(
            {"error": "Scheduling automatically also assigns referees, which you may not do."},
            403,
        )
    confirm = read_confirm(body)
    # As ``registry.confirmed_from_post``: only the stronger confirmation covers red kinds.
    allowed = registry.CONFIRMABLE_KINDS if confirm["strong"] else registry.AMBER_KINDS
    tz = tournament_tz(api.tournament)
    try:
        resolve_match(
            match,
            version=match.version,
            actor=api.request.user,
            confirmed_kinds=confirm["kinds"] & allowed,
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
    return f"{match.scheduled_start.astimezone(tz):%a %-d %b %H:%M %Z}, {match.field.name}"


def _proposal(placement, tz) -> str:
    """The slot Schedule automatically found, as the conflict notice names it."""
    referees = ", ".join(
        f"{referee.person.full_name} ({role})" for referee, role in placement.assignments
    )
    return (
        f"Proposed: {placement.start.astimezone(tz):%a %-d %b %H:%M %Z}, {placement.field.name}"
        + (f"; referees {referees}" if referees else "")
        + "."
    )


def shift(api, body, matches, minutes):
    """Move the selected matches of one stage together by ``minutes``. The ripple says what the
    shift collides with: ``preview`` answers per match for the drag, the first real call asks,
    the confirmed one writes through ``change_schedule`` with the problems the user saw accepted.
    A red level (a team in two places, a played match) needs the stronger confirmation."""
    from soccer.schedule import ripple

    stages = {m.stage_id for m in matches}
    if len(stages) != 1:
        raise BadRequest("Select matches of one stage.")
    stage = matches[0].stage
    selection = {m.pk: m.version for m in matches}

    def allowed(match):
        # Pulled along only within the shifted stage: the shift moves the matches of one stage.
        return (
            match.stage_id == stage.pk
            and ripple.movable(match)
            and MOVER.may_move(api.staff, match)
        )

    if body.get("preview") and body.get("expand"):
        # "Move the colliding matches too".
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
    confirm = read_confirm(body)
    # A move of published matches requires an explicit acknowledgement as well as
    # the signed preview token that records the warnings the user accepted.
    published = sum(1 for m in matches if m.is_published)
    tz = tournament_tz(api.tournament)
    if (
        not confirm["shift"]
        or not confirm["token"]
        or (result.level == registry.RED and not confirm["strong"])
        or (published and not confirm["published"])
    ):
        return _ask_shift(result, tz, published)
    try:
        data = ripple.load_token(confirm["token"])
    except ripple.PreviewExpired:
        # The held plan is older than ten minutes: the current one is asked about again.
        return _ask_shift(result, tz, published, note=ripple.EXPIRED_NOTE)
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
        ):
            # Not the plan that was confirmed: the current one is shown, with its warnings.
            return _ask_shift(result, tz, published, note=ripple.CHANGED_NOTE)
        changes = [
            ScheduleChange(m, selection[m.pk], datetime.datetime.fromisoformat(start), m.field)
            for m in matches
            for pk, _version, start, _field in data["moves"]
            if pk == m.pk
        ]
        change_schedule(
            changes,
            actor=api.request.user,
            accepted_problems=accepted,
            expected_versions=dict(data["watched"]),
        )
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
    return json_reply(
        {"ok": True, "message": f"Moved {MOVER.count(len(changes))} by {minutes} minutes."}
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


def _ask_shift(result, tz, published, note=None):
    return ask_shift(
        MOVER,
        [(m.old_start, m.new_start) for m in result.moves],
        tz,
        [f"{c.match.code}: {c.message}" for c in result.collisions],
        strong=result.level == registry.RED,
        token=result.token,
        published=published,
        note=note,
    )


def _matches(tournament):
    return (
        Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
        .with_timing()
        .select_related("stage_round", "home_team", "away_team", "field")
        .prefetch_related("match_referees__referee")
    )


def marks(api, match, days, minutes_from, minutes_to):
    """Amber, red and swap marks for the match being dragged."""
    if match.stage.league.league_type != "soccer":
        return json_reply({"error": "You may not move this match."}, 403)
    return json_reply(
        calendar_moves.move_marks(
            match,
            days,
            movable_other=lambda other: MOVER.may_move(api.staff, other),
            minutes_from=minutes_from,
            minutes_to=minutes_to,
        )
    )


def swap(api, body):
    """Swap the slots of two matches in one audited operation. It always asks first."""
    a, b = (MOVER.row(api.tournament, body.get(side)) for side in ("a", "b"))
    for match in (a, b):
        if not MOVER.may_move(api.staff, match):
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
        changes = swap_changes(a, b)
    except ScheduleChangeError as exc:
        return refuse(exc.errors, stale=exc.stale)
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
        tz = tournament_tz(api.tournament)

        def when(match):
            return f"{match.scheduled_start.astimezone(tz):%H:%M %Z}"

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
        change_schedule(
            changes,
            actor=api.request.user,
            confirmed_kinds=confirm["kinds"],
            accepted_problems=verdict.accepted,
        )
    except ScheduleChangeError as exc:
        if exc.needs_confirm:
            return ask_confirm(exc.errors, kinds=exc.confirm_kinds, swap=True)
        return refuse(exc.errors, stale=exc.stale)
    return json_reply({"ok": True, "message": f"Swapped {a.code} and {b.code}."})


def _swap_row(row) -> dict:
    return {"id": row.match.pk, "code": row.match.code, "messages": row.messages}


def move_column(api, body):
    """Move matches to another table.

    ``{target, matches: [ids]}`` (select them and drag them to another column) or
    ``{target, source, since}`` (a table is out from ``since`` on: every match left on it moves,
    or none does), with ``move_hours`` (the table's hours from ``since`` on go to the target
    too), ``confirm`` (match ids whose warnings were accepted) and ``preview`` (judge and roll
    back). Anyone who may change a league's schedule moves its matches; the fields capability
    grants the move for that table's matches; the tables' hours follow only for someone who may
    change them."""
    from core.scopes import may_write_field
    from core.visibility import Visibility
    from soccer.schedule.table_swap import TableSwapError, remaining_matches, run_move, run_swap

    tournament, staff = api.tournament, api.staff
    soccer_fields = tournament.fields.filter(group=Field.Group.SOCCER)
    target = soccer_fields.filter(pk=parse_pk(body.get("target"))).first()
    if target is None:
        raise BadRequest("Choose the field to move to.")
    confirm = parse_pks(body.get("confirm", []))
    apply = not body.get("preview")
    source_pk = None

    def allowed(match):
        caps = staff.caps(match.stage.league)
        if Cap.SCHEDULE_EDIT in caps:
            return True
        return Cap.TOURNAMENT_FIELDS_MANAGE in caps and match.field_id == source_pk

    try:
        if body.get("matches"):
            ids = parse_pks(body["matches"])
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
                actor=api.request.user,
                apply=apply,
                allowed=allowed,
            )
        else:
            source = soccer_fields.filter(pk=parse_pk(body.get("source"))).first()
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
                move_hours=bool(body.get("move_hours"))
                and may_write_field(staff, source, tournament)
                and may_write_field(staff, target, tournament),
                confirm_pks=confirm,
                actor=api.request.user,
                apply=apply,
                allowed=allowed,
            )
    except TableSwapError as exc:
        if "archived" in str(exc).lower():
            return archived_response(api.request, tournament)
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


def publish_rows(staff, tournament, ids) -> list:
    """The matches of ``ids`` the caller may publish (``schedule.edit`` in their league), with
    what their snapshot and matchup read."""
    rows = Match.objects.filter(pk__in=ids, stage__league__tournament=tournament)
    return [
        m
        for m in rows.select_related(
            "stage__league", "field", "home_team", "away_team"
        ).prefetch_related("match_referees")
        if Cap.SCHEDULE_EDIT in staff.caps(m.stage.league)
    ]


def publish(tournament, rows, verb, actor):
    result = publishing.set_visibility(tournament, [m.pk for m in rows], verb, actor=actor)
    return result.changed, result.skipped, result.changed_ids


def placeholders(tournament, rows, hide, actor) -> int:
    return publishing.set_hide_placeholders(tournament, [m.pk for m in rows], hide, actor=actor)


MOVER = Mover(
    noun="match",
    plural="matches",
    id_key="match",
    rows=_matches,
    name=lambda match: match.code,
    movable=lambda match: match.is_reschedulable,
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
)
