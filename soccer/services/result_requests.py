"""Reading a submitted match result and answering it: the JSON of the results desk and the referee
app."""

from __future__ import annotations

import datetime
import json

from django.http import JsonResponse

from soccer.services.match_writes import MAX_INT4


def current_state(match):
    """The row fields a 409 body reports back so the client can reconcile."""
    return {
        "status": match.status,
        "home_goals": match.home_goals,
        "away_goals": match.away_goals,
        "version": match.version,
    }


def invalid_response(errors):
    return JsonResponse({"ok": False, "reason": "invalid", "errors": errors}, status=422)


def result_body(match, saved) -> dict:
    """The 200 body of a JSON result submit; ``saved`` is its ``match_writes.FollowUp``."""
    return {
        "ok": True,
        "code": match.code,
        "home_goals": match.home_goals,
        "away_goals": match.away_goals,
        "home_points": match.home_points,
        "away_points": match.away_points,
        "version": match.version,
        "propagation_failed": saved.propagation_failed,
    }


def coerce_nonneg_int(value, field, errors):
    """A non-negative int4, else None with a field error; rejects bools, floats and signs."""
    if value is None or value == "":
        errors[field] = ["required"]
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and value.isdecimal():
        number = int(value)
    else:
        errors[field] = ["must be a non-negative integer"]
        return None
    if not 0 <= number <= MAX_INT4:
        errors[field] = ["must be a non-negative integer in range"]
        return None
    return number


def parse_json_body(request):
    """A JSON (or form-encoded) POST as a mapping; None when malformed."""
    if request.content_type != "application/json":
        return request.POST
    try:
        raw = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return None
    return raw if isinstance(raw, dict) else None


def parse_score_fields(body, errors):
    """``(home_goals, away_goals, version, comment)``, filling ``errors``.

    Only a missing/``None`` comment becomes ``""``; a falsy non-string is an error.
    """
    home = coerce_nonneg_int(body.get("home_goals"), "home_goals", errors)
    away = coerce_nonneg_int(body.get("away_goals"), "away_goals", errors)
    version = coerce_nonneg_int(body.get("version"), "version", errors)
    comment = body.get("comment", "")
    if comment is None:
        comment = ""
    elif not isinstance(comment, str):
        errors["comment"] = ["must be a string"]
        comment = ""
    elif "\x00" in comment:
        errors["comment"] = ["must not contain NUL bytes"]
    return home, away, version, comment.strip()[:2000]


def parse_device_time(raw):
    """The submitting device's clock as an aware UTC datetime, or None.

    Optional and advisory: a missing, non-string, naive (no offset) or unparseable value is
    ignored, never an error. ISO-8601 with an offset, e.g. ``2026-11-03T14:05:09+01:00`` or ``...Z``.
    """
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 64:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(raw.strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(datetime.UTC)
    except ValueError, OverflowError:
        return None


def parse_optional_points(body, errors):
    """``(home_points, away_points)``: both absent -> ``(None, None)``; one alone is an error."""
    raw = [body.get("home_points"), body.get("away_points")]
    if all(v in (None, "") for v in raw):
        return None, None
    if any(v in (None, "") for v in raw):
        errors["__all__"] = ["home_points and away_points must be given together"]
        return None, None
    home = coerce_nonneg_int(raw[0], "home_points", errors)
    away = coerce_nonneg_int(raw[1], "away_points", errors)
    return home, away


def parse_confirmed(body) -> list[str]:
    """Warning codes the caller says it confirmed: the ``confirm`` list of a ``parse_json_body``
    body, a JSON object or a form post (one ``confirm`` field per code)."""
    raw = body.getlist("confirm") if hasattr(body, "getlist") else body.get("confirm")
    if not isinstance(raw, list):
        return []
    return [c.strip() for c in raw if isinstance(c, str) and c.strip()]
