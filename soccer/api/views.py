"""Token-authenticated referee API; shapes and status codes are a contract with the app."""

from __future__ import annotations

import datetime
import hashlib
import json
from dataclasses import dataclass

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_ratelimit.decorators import ratelimit
from prometheus_client import Counter

from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.ratelimit import client_ip
from inspection.points import notices_for_league
from inspection.rules import block_message
from inspection.team_notes import confirmed_notes
from soccer.api.auth import ADDRESS_RATE, authenticate_capability_token, capability_token_key
from soccer.api.reconcile import parse_actual_modules, side_team, try_reconcile_actual_modules
from soccer.inspection_gate import KIND
from soccer.models import Match, MatchCapabilityToken, Module, ResultSubmission
from soccer.results.scoring import result_warnings
from soccer.schedule.timing import effective_match_timing
from soccer.services.match_writes import (
    InvalidResult,
    comment_marks,
    commit_result,
    completion_payload,
    follow_up,
)
from soccer.services.result_requests import (
    current_state,
    parse_device_time,
    parse_json_body,
    parse_score_fields,
    result_body,
)

IDEMPOTENCY_REPLAYS = Counter(
    "rcj_idempotency_replays_total", "Stored referee app results returned for matching retries."
)


class _Refused(Exception):
    """An answer other than 200, as the app reads it: the status code, why, and its details."""

    def __init__(self, status, reason, **details):
        self.status, self.body = status, {"ok": False, "reason": reason, **details}
        super().__init__(reason)


def _unauthorized():
    """No such token, or one that was revoked or expired since."""
    return _Refused(401, "unauthorized")


def _invalid(errors):
    return _Refused(422, "invalid", errors=errors)


@method_decorator(csrf_exempt, name="dispatch")
class _RefereeAPIView(View):
    """Answers what a handler refuses.

    The ``@ratelimit`` decorators stay on each handler: their default group is the function they
    decorate, so on a shared method all endpoints would use up one allowance.
    """

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except _Refused as exc:
            return JsonResponse(exc.body, status=exc.status)
        except TournamentArchived:
            return JsonResponse({"ok": False, "reason": "archived"}, status=423)


def _authenticate(request) -> MatchCapabilityToken:
    """The live token of the call.

    The rate-limit check comes first: the ``@ratelimit`` decorators on each handler have
    already set ``request.limited``, and a limited caller must not reach the token lookup.
    """
    if getattr(request, "limited", False):
        raise _Refused(429, "rate_limited")
    token = authenticate_capability_token(request)
    if token is None:
        raise _unauthorized()
    return token


def _lock_token(token):
    """The token row under ``select_for_update``: the authority on consumed/revoked state."""
    return MatchCapabilityToken.objects.select_for_update().get(pk=token.pk)


def _sha256_json(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _request_hash(
    home,
    away,
    comment,
    home_confirmed=False,
    away_confirmed=False,
    actual_modules_present=False,
    actual_modules=None,
    comment_teams=(),
):
    payload = {
        "home_goals": home,
        "away_goals": away,
        "comment": comment,
        "home_confirmed": home_confirmed,
        "away_confirmed": away_confirmed,
    }
    if actual_modules_present:
        payload["actual_modules"] = actual_modules or {"home": [], "away": []}
    # Only when there are marks: a request without them hashes as it did before they existed,
    # so the hashes stored then still match their retries.
    if comment_teams:
        payload["comment_teams"] = sorted(set(comment_teams))
    return _sha256_json(payload)


def _legacy_request_hash(home, away, comment):
    """Hash shape stored before the confirmation fields existed."""
    return _sha256_json({"home_goals": home, "away_goals": away, "comment": comment})


@dataclass
class _Submission:
    """A validated result body plus every hash shape a stored replay may carry."""

    home: int
    away: int
    version: int
    idem: str
    comment: str
    home_confirmed: bool
    away_confirmed: bool
    actual_modules_present: bool
    actual_modules: dict
    # Optional device clock; not part of the request hash, so a retry with another clock replays.
    device_submitted_at: datetime.datetime | None = None
    # Optional ids of the teams the comment is about; part of the request hash when given.
    comment_teams: tuple = ()

    @classmethod
    def parse(cls, body) -> _Submission:
        errors = {}
        home, away, version, comment = parse_score_fields(body, errors)
        idem = body.get("idempotency_key")
        if not isinstance(idem, str) or not idem.strip():
            errors["idempotency_key"] = ["required"]
        confirmed = {}
        for side in ("home", "away"):
            value = body.get(f"{side}_confirmed")
            if value is not None and not isinstance(value, bool):
                errors[f"{side}_confirmed"] = ["must be a boolean"]
            confirmed[side] = value is True
        teams = body.get("comment_teams")
        if teams is None:
            teams = []
        elif not isinstance(teams, list) or any(
            isinstance(pk, bool) or not isinstance(pk, int) for pk in teams
        ):
            errors["comment_teams"] = ["must be a list of ids"]
        present = "actual_modules" in body
        modules = (
            parse_actual_modules(body["actual_modules"]) if present else {"home": [], "away": []}
        )
        if errors:
            raise _invalid(errors)
        return cls(
            home=home,
            away=away,
            version=version,
            idem=idem.strip()[:128],
            comment=comment,
            home_confirmed=confirmed["home"],
            away_confirmed=confirmed["away"],
            actual_modules_present=present,
            actual_modules=modules,
            device_submitted_at=parse_device_time(body.get("device_submitted_at")),
            comment_teams=tuple(teams),
        )

    @property
    def request_hash(self):
        return _request_hash(
            self.home,
            self.away,
            self.comment,
            self.home_confirmed,
            self.away_confirmed,
            actual_modules_present=self.actual_modules_present,
            actual_modules=self.actual_modules,
            comment_teams=self.comment_teams,
        )

    def is_compatible_replay(self, prior):
        """Whether ``prior`` is a same-payload replay, including two historical hash shapes.

        Rows hashed before the confirmation fields existed match only a confirmation-free
        retry (new information is never swallowed); rows hashed while ``actual_modules``
        was ignored match a retry that carries it. Both shapes predate comment marks, so a
        retry with marks matches neither.
        """
        if prior.request_hash == self.request_hash:
            return True
        if self.comment_teams:
            return False
        if not (self.home_confirmed or self.away_confirmed) and prior.request_hash == (
            _legacy_request_hash(self.home, self.away, self.comment)
        ):
            return True
        return self.actual_modules_present and prior.request_hash == _request_hash(
            self.home, self.away, self.comment, self.home_confirmed, self.away_confirmed
        )

    def matches_row(self, match, reporter_id):
        marks = comment_marks(match, self.comment, self.comment_teams)
        return (
            match.status == Match.Status.COMPLETED
            and match.home_goals == self.home
            and match.away_goals == self.away
            and match.comment == self.comment
            and match.home_confirmed == self.home_confirmed
            and match.away_confirmed == self.away_confirmed
            and match.reported_by_id == reporter_id
            and match.comment_about_home == marks["comment_about_home"]
            and match.comment_about_away == marks["comment_about_away"]
        )


def _team_module_macs(team):
    """MAC of each fielded robot's comm module, indexed by robot number (``""`` for none)."""
    profile = getattr(team.league, "inspection_setup", None)
    if profile is None:
        return []
    by_robot = {}
    for mac, number in (
        Module.objects.filter(robot__team=team, robot__number__lte=profile.robots_per_team)
        .order_by("robot__number", "mac_address")
        .values_list("mac_address", "robot__number")
    ):
        by_robot.setdefault(number, mac)
    return [by_robot.get(n, "") for n in range(1, profile.robots_per_team + 1)]


def _checklist_payload(inspection):
    """The checklist version an inspection was recorded against, or ``None`` for no inspection."""
    if inspection is None:
        return None
    version = inspection.checklist_version
    return {"name": version.checklist.name, "version": version.number}


def _block_payload(match, clearances=None):
    """The pre-kick-off block as the app reads it (``blocked`` only when no robot can play)."""
    blocks = KIND.block(match, clearances=clearances)
    payload = {
        "home_inspection_conditions": [],
        "away_inspection_conditions": [],
        "blocked": any(block.blocked for block in blocks),
        "block_message": block_message(blocks),
    }
    for block in blocks:
        payload[f"{block.side}_inspection_conditions"] = [
            {"id": c.pk, "robot": robot.number, "text": c.text, "met": c.is_met}
            for robot in block.cant_play
            for c in robot.open_conditions
        ]
    return payload


def _match_payload(match):
    tournament = match.stage.league.tournament
    timing = effective_match_timing(match)
    clearances = KIND.clearances([match])
    payload = {"match_code": match.code, "match_number": match.number}
    notes = list(confirmed_notes(KIND, match).values_list("team_id", "note"))
    mode = None
    # Every per-side key is always present; an unresolved placeholder side is empty/"missing".
    for side in ("home", "away"):
        team = side_team(match, side)
        clearance = clearances.get((match.pk, side))
        mode = mode or (clearance.mode if clearance else None)
        payload[f"{side}_team"] = team.name if team else None
        payload[f"{side}_team_id"] = team.pk if team else None
        payload[f"{side}_team_notes"] = [note for pk, note in notes if team and pk == team.pk]
        payload[f"{side}_module_macs"] = _team_module_macs(team) if team else []
        payload[f"{side}_inspection_status"] = clearance.status if clearance else "missing"
        payload[f"{side}_inspection_notes"] = (
            [{"robot": r.number, "note": r.note} for r in clearance.robots if r.note]
            if clearance
            else []
        )
        payload[f"{side}_inspection_robots"] = (
            [
                {
                    "robot": r.number,
                    # "cleared": an ok robot whose Conditional was cleared; the team's status
                    # above still counts it as ok.
                    "status": "cleared" if r.cleared else r.status,
                    "note": r.note,
                    # Follows the league's missing-inspection setting like ``{side}_can_play``;
                    # ``status`` still says whether the robot is cleared.
                    "can_play": r.can_play or clearance.on_missing != "block",
                    "needs": [str(need) for need in r.needs],
                    "pregame_inspected": r.pregame_inspected,
                    "checklist": _checklist_payload(r.inspection),
                }
                for r in clearance.robots
            ]
            if clearance
            else []
        )
        payload[f"{side}_can_play"] = not clearance.blocked if clearance else True
    payload["inspection_mode"] = mode
    payload["inspection_notices"] = notices_for_league(match.stage.league)
    payload.update(_block_payload(match, clearances))
    payload.update(
        field=match.field.short_name if match.field_id else None,
        # Deprecated alias of ``field``: soccer-referee-app still reads ``venue``.
        venue=match.field.short_name if match.field_id else None,
        scheduled_start=match.scheduled_start.isoformat() if match.scheduled_start else None,
        duration_seconds=int(timing.slot_duration.total_seconds()),
        slot_duration_seconds=int(timing.slot_duration.total_seconds()),
        period_duration_seconds=int(timing.period_duration.total_seconds()),
        half_time_duration_seconds=int(timing.half_time_duration.total_seconds()),
        play_duration_seconds=int(timing.play_duration.total_seconds()),
        timezone=tournament.timezone,
        version=match.version,
        status=match.status,
    )
    return payload


class MatchDetailAPIView(_RefereeAPIView):
    @method_decorator(ratelimit(key=client_ip, rate=ADDRESS_RATE, method="GET", block=False))
    @method_decorator(ratelimit(key=capability_token_key, rate="120/h", method="GET", block=False))
    def get(self, request):
        return JsonResponse({"ok": True, **_match_payload(_authenticate(request).match)})


class MatchConditionsAPIView(_RefereeAPIView):
    """Confirm open inspection conditions of this match's teams before kick-off.

    Body: ``{"conditions": [id, ...]}`` (ids from ``*_inspection_conditions``). Unknown ids,
    other matches' conditions and met ones are ignored. Idempotent: repeating it confirms
    nothing new. It does not use up the token.
    """

    @method_decorator(ratelimit(key=client_ip, rate=ADDRESS_RATE, method="POST", block=False))
    @method_decorator(ratelimit(key=capability_token_key, rate="120/h", method="POST", block=False))
    def post(self, request):
        token = _authenticate(request)
        body = parse_json_body(request)
        ids = body.get("conditions") if isinstance(body, dict) else None
        if not isinstance(ids, list) or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in ids
        ):
            raise _invalid({"conditions": ["must be a list of ids"]})
        match = token.match
        marker = {"via_token": {"id": token.pk, "match": match.code}}
        with audit_context(actor=token.created_by, additional_data=marker), transaction.atomic():
            lock_tournament(match.stage.league.tournament_id)
            if _lock_token(token).revoked_at is not None:
                raise _unauthorized()
            match.refresh_from_db()
            if match.status != Match.Status.SCHEDULED:
                raise _Refused(409, "terminal")
            confirmed = KIND.confirm_conditions(match, ids, user=token.created_by, via="app")
        return JsonResponse({"ok": True, "confirmed": confirmed, **_block_payload(match)})


class MatchResultAPIView(_RefereeAPIView):
    @method_decorator(ratelimit(key=client_ip, rate=ADDRESS_RATE, method="POST", block=False))
    @method_decorator(ratelimit(key=capability_token_key, rate="120/h", method="POST", block=False))
    def post(self, request):
        token = _authenticate(request)
        body = parse_json_body(request)
        if body is None:
            raise _invalid({"__all__": ["malformed body"]})
        sub = _Submission.parse(body)
        # Every write of the submission (the result, propagated bracket placeholders,
        # reconciled module MACs) names the link it came through: the actor alone is
        # ``token.created_by``, the same as a web-UI edit by the token's issuer.
        # The app runs during a game: robot lines it writes are gameplay and everything it
        # touches (a reconciled module) involves this match.
        marker = {
            "via_token": {"id": token.pk, "match": token.match.code},
            "context": "gameplay",
            "context_match": {"id": token.match_id, "code": token.match.code},
        }
        with audit_context(actor=token.created_by, additional_data=marker):
            return self._submit(token, sub)

    def _submit(self, token, sub):
        replay = self._replay_response(token, sub)
        if replay is not None:
            return replay

        # Replays above still answer: they report a write that landed before the archive.
        # Fast path only; ``_commit`` re-checks under the tournament row lock.
        if token.match.stage.league.tournament.is_archived:
            raise TournamentArchived(token.match.stage.league.tournament)

        # Past here is NEW work, so a spent token must be refused before the CAS:
        # otherwise a consumed token with a fresh key could overwrite a reopened match.
        # ``consumed_at`` was just re-read by the replay check above.
        if token.consumed_at is not None:
            current = Match.objects.get(pk=token.match_id)
            raise _Refused(409, "consumed", current=current_state(current))

        match = token.match
        # Decided elsewhere, whatever the payload holds; unless it is our own unrecorded write.
        if match.status != Match.Status.SCHEDULED:
            return self._recover_after_cas_miss(token, match, sub) or self._refuse(match)
        # Informational only: the app may still send a score for a blocked robot's team.
        warning = block_message(KIND.block(match))
        payload = completion_payload(
            match,
            sub.home,
            sub.away,
            sub.comment,
            token.created_by,
            comment_teams=sub.comment_teams,
            home_confirmed=sub.home_confirmed,
            away_confirmed=sub.away_confirmed,
            device_submitted_at=sub.device_submitted_at,
        )
        try:
            committed = self._commit(match, payload, sub.version, token)
        except InvalidResult as exc:
            raise _invalid(exc.errors) from exc
        if committed:
            response = self._finalize(token, match, sub, warning)
        else:
            response = self._recover_after_cas_miss(token, match, sub)
        return response or self._refuse(match)

    def _replay_response(self, token, sub):
        """Stored response for a same-key replay; 409 for a same-key different payload.

        Decided under the token row lock, which the revoke view also takes: a revocation
        that committed first is always seen (a 401, stored replays included).
        One landing after this decision is indistinguishable from one arriving with the
        response already on the wire. Also refreshes ``token``'s liveness fields.
        """
        with transaction.atomic():
            locked = _lock_token(token)
            for field in ("consumed_at", "revoked_at", "expires_at"):
                setattr(token, field, getattr(locked, field))
            if not token.is_live():
                raise _unauthorized()
            prior = ResultSubmission.objects.filter(token=token, idempotency_key=sub.idem).first()
        if prior is None:
            return None
        if not sub.is_compatible_replay(prior):
            raise _Refused(409, "idempotency_key_reused")
        IDEMPOTENCY_REPLAYS.inc()
        return JsonResponse(prior.response_body, status=prior.response_status)

    def _commit(self, match, payload, version, token):
        # The token lock spans the CAS: a revocation either commits first (nothing is
        # written) or waits and only governs later use. Expiry is not re-checked; it is
        # not an operator action and the replay check already covers it. The tournament
        # row lock serialises the CAS with TournamentArchiveView the same way; it is taken
        # first, as the tournament delete cascade does, so the two cannot deadlock.
        with transaction.atomic():
            lock_tournament(match.stage.league.tournament_id)
            if _lock_token(token).revoked_at is not None:
                raise _unauthorized()
            return commit_result(match, payload, version=version, actor=token.created_by)

    def _finalize(self, token, match, sub, warning=""):
        """Propagate, consume the token and record the reply; None if consumed concurrently."""
        out = {
            **result_body(match, follow_up(match, actor=token.created_by)),
            "home_confirmed": match.home_confirmed,
            "away_confirmed": match.away_confirmed,
        }
        if warning:
            out["inspection_warning"] = warning
        # Advisory only: the result is already saved; the app may show these to the referee.
        # The API takes no points, so the saved points are always the scheme's own and only
        # ``at_cap`` can fire here; ``points_mismatch`` is for hand-awarded results on the desk.
        out["warnings"] = result_warnings(
            match.stage.league.scoring(),
            match.home_goals,
            match.away_goals,
            match.home_points,
            match.away_points,
        )
        recorded = self._record(token, sub.idem, sub.request_hash, out)
        if recorded is None:
            return None
        submission, replayed = recorded
        if not sub.is_compatible_replay(submission):
            raise _Refused(409, "idempotency_key_reused")
        if sub.actual_modules_present:
            try_reconcile_actual_modules(match, submission, sub.actual_modules)
        if replayed:
            IDEMPOTENCY_REPLAYS.inc()
        return JsonResponse(submission.response_body, status=submission.response_status)

    def _recover_after_cas_miss(self, token, match, sub):
        # A concurrent same-key request may have won between the replay check and the CAS.
        replay = self._replay_response(token, sub)
        if replay is not None:
            return replay

        # Our own committed-but-unrecorded write (crash between CAS and _record): the full
        # field + reporter match never claims another user's completion. Propagation re-runs
        # because the crash may have preceded it. The token lock is held across it so a
        # revocation serialises with the side effects: committed first, none run.
        current = Match.objects.get(pk=match.pk)
        if sub.matches_row(current, token.created_by_id):
            with transaction.atomic():
                # Match revoke's tournament -> token order before propagation. This
                # result already committed, so an archive must not refuse its reply.
                lock_tournament(current.stage.league.tournament_id, refuse_archived=False)
                locked = _lock_token(token)
                if locked.revoked_at is not None:
                    raise _unauthorized()
                if locked.consumed_at is None:
                    return self._finalize(token, current, sub)
        return None

    def _refuse(self, match):
        current = Match.objects.get(pk=match.pk)
        state = current_state(current)
        if current.status != Match.Status.SCHEDULED:
            state["reported_by"] = current.reported_by_id
            raise _Refused(409, "terminal", current=state)
        raise _Refused(409, "conflict", current=state)

    def _record(self, token, idem, req_hash, out):
        """Consume the token at most once and store the reply, under a token row lock.

        ``(submission, replayed)`` for a new result or same-key replay, or None
        when a different submission already consumed the token. Revocation is not checked:
        callers either just won the commit against it (the accepted result is recorded, the
        revocation governs later use) or hold the token lock since checking it.
        """
        with transaction.atomic():
            locked = _lock_token(token)
            if locked.consumed_at is not None:
                existing = ResultSubmission.objects.filter(
                    token=token, idempotency_key=idem
                ).first()
                return None if existing is None else (existing, True)
            locked.consumed_at = timezone.now()
            locked.save(update_fields=["consumed_at"])
            token.consumed_at = locked.consumed_at
            submission = ResultSubmission.objects.create(
                token=token,
                idempotency_key=idem,
                request_hash=req_hash,
                response_status=200,
                response_body=out,
            )
        return submission, False
