"""The calendar's match writes, each through the services the forms use:

* ``calendar/move/`` moves one match: ``soccer.calendar.moves`` evaluates it with the schedule
  checks and ``change_schedule`` writes it;
* ``calendar/swap/`` swaps two matches' slots in one ``swap_match_slots`` call (always asks);
* ``calendar/unplace/`` takes a match off the calendar (``calendar_moves.unplace_match``);
* ``calendar/shift/`` moves the selected matches of one stage together (``soccer.schedule.ripple``);
* ``calendar/move-column/`` moves matches to another table.
"""

from __future__ import annotations

import datetime
import zoneinfo

from core.concurrency import check_token
from core.mixins import archived_response
from core.models import Field
from core.roles import Cap
from core.views.calendar_api import (
    _accepted_keys,
    _Api,
    _ask,
    _BadRequest,
    _confirm,
    _json,
    _refuse,
    _strong_confirmed,
)
from soccer.calendar import moves as calendar_moves
from soccer.models import Match
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule


class CalendarMoveView(_Api):
    """Move one match to a table and start (``schedule.edit`` in its league)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        match = self.match(body.get("match"))
        if not self.may_move(match):
            return _json({"error": "You may not move this match."}, 403)
        start = self.local_time(body.get("start"))
        table = Field.objects.filter(pk=str(body.get("table", "")), tournament=self.tournament)
        table = table.first() if str(body.get("table", "")).isdigit() else None
        version = body.get("version")
        if table is None or not isinstance(version, int):
            raise _BadRequest("Name a field and the match's version.")
        check_token(match, version)
        confirm = _confirm(body)
        stage_hint = body.get("stage")
        faded = bool(body.get("faded")) or (
            isinstance(stage_hint, int) and stage_hint != match.stage_id
        )
        changes = [ScheduleChange(match, version, start, table)]
        verdict = calendar_moves.evaluate(changes, confirmed_kinds=confirm["kinds"])
        if verdict.refused:
            return _refuse(verdict.refused, stale=verdict.stale)
        lines = []
        need_faded = faded and not confirm["faded"]
        if need_faded:
            lines.append(
                f"{match.code} belongs to {match.stage.league.abbrev} {match.stage.name}, which "
                "is not what you are working on here. It is only shown faded as context."
            )
        need_strong = bool(verdict.hard) and not _strong_confirmed(verdict, confirm)
        if need_faded or need_strong or verdict.soft:
            return _ask(
                lines + verdict.hard + verdict.soft,
                strong=bool(verdict.hard),
                kinds=verdict.soft_kinds | confirm["kinds"],
                faded=faded,
                accepted=_accepted_keys(verdict),
            )
        try:
            calendar_moves.commit(
                changes, verdict, actor=request.user, confirmed_kinds=confirm["kinds"]
            )
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                return _ask(exc.errors, kinds=exc.confirm_kinds, faded=faded)
            return _refuse(exc.errors, stale=exc.stale)
        return _json({"ok": True, "message": f"Moved {match.code}."})


class CalendarSwapView(_Api):
    """Swap the slots of two matches in one audited operation. It always asks first."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        a, b = self.match(body.get("a")), self.match(body.get("b"))
        for match in (a, b):
            if not self.may_move(match):
                return _json({"error": f"You may not move {match.code}."}, 403)
        versions = body.get("versions")
        if (
            not isinstance(versions, dict)
            or type(versions.get("a")) is not int
            or type(versions.get("b")) is not int
        ):
            raise _BadRequest("Name both matches' versions.")
        check_token(a, versions["a"])
        check_token(b, versions["b"])
        confirm = _confirm(body)
        try:
            calendar_moves.swap_match_slots_check(a, b)
        except ScheduleChangeError as exc:
            return _refuse(exc.errors, stale=exc.stale)
        changes = calendar_moves.swap_changes(a, b)
        verdict = calendar_moves.evaluate(changes, confirmed_kinds=confirm["kinds"])
        if verdict.refused:
            return _refuse(verdict.refused, stale=verdict.stale)
        faded = bool(body.get("faded")) and not confirm["faded"]
        if (
            not confirm["swap"]
            or (verdict.hard and not _strong_confirmed(verdict, confirm))
            or verdict.soft
            or faded
        ):
            lines = [
                f"{a.code} and {b.code} swap slots: {b.code} goes to {a.field} "
                f"{self._when(a)}, {a.code} to {b.field} {self._when(b)}."
            ]
            if faded:
                lines.append(
                    "One of these matches is not what you are working on here. "
                    "It is only shown faded as context."
                )
            return _ask(
                lines + verdict.hard + verdict.soft,
                strong=bool(verdict.hard),
                kinds=verdict.soft_kinds | confirm["kinds"],
                faded=bool(body.get("faded")),
                swap=True,
                accepted=_accepted_keys(verdict),
            )
        try:
            calendar_moves.commit(
                changes, verdict, actor=request.user, confirmed_kinds=confirm["kinds"], swap=(a, b)
            )
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                return _ask(exc.errors, kinds=exc.confirm_kinds, swap=True)
            return _refuse(exc.errors, stale=exc.stale)
        return _json({"ok": True, "message": f"Swapped {a.code} and {b.code}."})

    def _when(self, match) -> str:
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        return f"{match.scheduled_start.astimezone(tz):%H:%M}"


class CalendarUnplaceView(_Api):
    """Take one match off the calendar: dropping it back on the fixtures box (``schedule.edit``).

    A match of another stage than the one the page works on is faded there, so it asks first."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        match = self.match(body.get("match"))
        if not self.may_move(match):
            return _json({"error": "You may not move this match."}, 403)
        version = body.get("version")
        if not isinstance(version, int):
            raise _BadRequest("Name the match's version.")
        check_token(match, version)
        stage_hint = body.get("stage")
        faded = isinstance(stage_hint, int) and stage_hint != match.stage_id
        confirm = _confirm(body)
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
                    match, assigned, zoneinfo.ZoneInfo(self.tournament.timezone)
                )
            )
        if lines:
            return _ask(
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
            return _refuse(exc.errors, stale=exc.stale)
        return _json({"ok": True, "message": f"{match.code} is unscheduled."})


class CalendarShiftView(_Api):
    """Move the selected matches of one stage together by a delta: the drag of a selection
    (``schedule.edit`` in the league). The ripple service (``soccer.schedule.ripple``) says what the shift
    collides with: ``preview`` answers per match for the drag, the first real call asks (the
    pop-up on top of the calendar), the confirmed one writes through ``change_schedule`` with the
    problems the user saw accepted. A red level (a team in two places, a played match) needs the
    stronger confirmation. Nothing is refused for a clash."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        from soccer.schedule import ripple

        body = self.body()
        minutes = body.get("minutes")
        rows = body.get("matches")
        if type(minutes) is not int or not minutes or minutes % 5:
            raise _BadRequest("Shift by a number of minutes in steps of 5.")
        if not isinstance(rows, list) or not rows:
            raise _BadRequest("Select one or more matches.")
        selection = {}
        matches = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get("version")) is not int:
                raise _BadRequest("Send each match with its version.")
            match = self.match(row.get("id"))
            if match.pk in selection:
                raise _BadRequest("Each match only once.")
            if not self.may_move(match):
                return _json({"error": f"You may not move {match.code}."}, 403)
            check_token(match, row["version"])
            selection[match.pk] = row["version"]
            matches.append(match)
        stages = {m.stage_id for m in matches}
        if len(stages) != 1:
            raise _BadRequest("Select matches of one stage.")
        stage = matches[0].stage
        result = ripple.preview(stage, selection, minutes)
        if result.errors:
            return _refuse(result.errors, stale=False)
        if body.get("preview"):
            return _json({"ok": True, "levels": _levels_by_match(result)})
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
            return _ask_shift(result, matches, minutes, self.tournament.timezone, published)
        try:
            data = ripple.load_token(raw["token"])
            current = ripple.load_token(result.token)
            if data["t"] != self.tournament.pk or data["moves"] != current["moves"]:
                raise ScheduleChangeError(
                    ["The selected shift changed. Preview it again."], stale=True
                )
            accepted = {tuple(pair) for pair in data["accepted"]}
            if (
                "warnings" not in data
                or {tuple(row) for row in current["warnings"]}
                - {tuple(row) for row in data["warnings"]}
                or {tuple(pair) for pair in current["accepted"]} - accepted
                or set(dict(current["watched"])) - set(dict(data["watched"]))
                or (current.get("confirm_grid") and not data.get("confirm_grid"))
            ):
                return _ask_shift(result, matches, minutes, self.tournament.timezone, published)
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
            return _refuse(exc.errors, stale=exc.stale)
        count = len(changes)
        return _json(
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


def _ask_shift(result, matches, minutes, tz_name, published=0):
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
    return _json(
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


class CalendarMoveColumnView(_Api):
    """Move matches to another table, the regular gesture (P-C12; CAL-13 b, CAL-14 b, K-7).

    POST ``{target, matches: [ids]}`` (select them and drag them to another column) or
    ``{target, source, since}`` (a table is out from ``since`` on: every match left on it moves),
    with ``move_hours`` (one tick in the one dialog: the table's hours from ``since`` on go to the
    target too; off, only the matches move; the older ``availability`` still works), ``confirm`` (match
    ids whose warnings were accepted) and ``preview`` (judge and roll back). The answer lists
    every match as moved, needs your confirmation or refused, like the old plan table. Anyone who
    may change a league's schedule moves its matches; the fields capability grants the move for
    that table's matches (it is the one who may close the table); the tables' playing times follow
    only for someone who may change them."""

    required_caps = Cap.SCHEDULE_VIEW

    def post(self, request, *args, **kwargs):
        from core.views.calendar import may_write_field
        from core.visibility import Visibility
        from soccer.schedule.table_swap import TableSwapError, remaining_matches, run_move, run_swap

        body = self.body()
        target = self.tournament.fields.filter(pk=_int(body.get("target"))).first()
        if target is None:
            raise _BadRequest("Choose the field to move to.")
        confirm = [int(i) for i in body.get("confirm", []) if str(i).isdigit()]
        apply = not body.get("preview")
        staff = self.staff

        def allowed(match):
            caps = staff.caps(match.stage.league)
            if Cap.SCHEDULE_EDIT in caps:
                return True
            return Cap.TOURNAMENT_FIELDS_MANAGE in caps and match.field_id == source_pk

        source = None
        source_pk = None
        try:
            if body.get("matches"):
                ids = [int(i) for i in body["matches"] if str(i).isdigit()]
                matches = list(
                    Match.objects.filter(pk__in=ids, stage__league__tournament=self.tournament)
                    .select_related("stage__league", "field")
                    .order_by("scheduled_start", "pk")
                )
                if apply:
                    self.check_items(body, [m for m in matches if allowed(m)])
                plan = run_move(
                    self.tournament,
                    matches,
                    target,
                    confirm_pks=confirm,
                    actor=request.user,
                    apply=apply,
                    allowed=allowed,
                )
            else:
                source = self.tournament.fields.filter(pk=_int(body.get("source"))).first()
                if source is None:
                    raise _BadRequest("Choose the field that is out.")
                source_pk = source.pk
                since = self.local_time(body.get("since"))
                if apply:
                    # Exactly what moves (the move leaves cancelled, forfeited and played
                    # matches), and only what this caller's calendar carries a token for:
                    # internal matches of leagues the caller cannot edit are not in the dataset.
                    shown = []
                    for m in remaining_matches(self.tournament, source, since):
                        caps = staff.caps(m.stage.league)
                        hidden = (
                            m.visibility == Visibility.INTERNAL and Cap.SCHEDULE_EDIT not in caps
                        )
                        if allowed(m) and Cap.SCHEDULE_VIEW in caps and not hidden:
                            shown.append(m)
                    self.check_items(body, shown)
                plan = run_swap(
                    self.tournament,
                    source,
                    target,
                    since,
                    mode="move" if body.get("move_hours") else body.get("availability", "none"),
                    confirm_pks=confirm,
                    actor=request.user,
                    apply=apply,
                    allowed=allowed,
                    may_change_availability=may_write_field(staff, source, self.tournament)
                    and may_write_field(staff, target, self.tournament),
                )
        except TableSwapError as exc:
            if "archived" in str(exc).lower():
                return archived_response(request, self.tournament)
            raise _BadRequest(str(exc)) from exc
        return _json(
            {
                "ok": True,
                "applied": apply,
                "target": target.name,
                "availability": plan.availability,
                "moved": [_swap_row(r) for r in plan.of("moved")],
                "confirm": [_swap_row(r) for r in plan.of("confirm")],
                "refused": [_swap_row(r) for r in plan.of("refused")],
            }
        )


def _int(raw):
    return int(raw) if str(raw).isdigit() else None


def _swap_row(row) -> dict:
    return {
        "id": row.match.pk,
        "code": row.match.code,
        "messages": row.messages,
    }
