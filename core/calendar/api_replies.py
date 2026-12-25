"""The calendar API's replies (#553), shared by ``core.views.calendar_api`` and the sports'
calendar movers (``soccer.calendar.mover``, ``rescue.calendar_moves``).

``BadRequest`` and ``StaleRefusal`` are raised inside a calendar endpoint; its dispatch answers
them (400; 409 with the fresh page ``state``).
"""

from __future__ import annotations

from django.http import JsonResponse

from core.calendar.hours import move_text
from core.text import counted


class BadRequest(Exception):
    """What no client could mean (answered 400)."""


class StaleRefusal(Exception):
    """A service refused as stale (a change between the token check and the lock): answered like
    ``core.concurrency.Stale``, with ``message`` and ``state``."""


def json_reply(payload, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    return response


def read_confirm(body) -> dict:
    confirm = body.get("confirm") or {}
    if not isinstance(confirm, dict):
        raise BadRequest("confirm must be an object.")
    kinds = confirm.get("kinds") or []
    return {
        "kinds": frozenset(k for k in kinds if isinstance(k, str)),
        "accepted": frozenset(k for k in (confirm.get("accepted") or []) if isinstance(k, str)),
        "faded": bool(confirm.get("faded")),
        "swap": bool(confirm.get("swap")),
        "leagues": bool(confirm.get("leagues")),
        "overlaps": bool(confirm.get("overlaps")),
        # The confirmation was the stronger (red) one: it may cover red kinds too.
        "strong": bool(confirm.get("strong")),
        # A shift: the plan the user saw, and that it moves published items.
        "shift": bool(confirm.get("shift")),
        "published": bool(confirm.get("published")),
        "token": confirm["token"] if isinstance(confirm.get("token"), str) else "",
        "referees": confirm["referees"] if type(confirm.get("referees")) is int else None,
    }


def accepted_keys(verdict) -> list[str]:
    """The red clashes a verdict shows, as ``"<match pk>:<kind>"`` (what the user is asked about)."""
    return sorted(f"{pk}:{kind}" for pk, kind in verdict.accepted)


def strong_confirmed(verdict, confirm) -> bool:
    """Red needs the strong confirmation for exactly the clashes the user was shown: one that
    appeared after the question was asked asks again (the same per-kind rule as the amber ones)."""
    return set(accepted_keys(verdict)) <= confirm["accepted"]


def ask_confirm(
    lines, *, strong=False, kinds=(), faded=False, swap=False, accepted=(), referees=None
):
    return json_reply(
        {
            "referees": referees,
            "needs_confirm": True,
            "strong": strong,
            "faded": faded,
            "swap": swap,
            "kinds": sorted(kinds),
            "accepted": list(accepted),
            "warnings": lines,
        },
        409,
    )


def ask_shift(mover, moves, tz, warnings, *, strong, token, published=0, note=None):
    """Ask about a shift of ``mover``'s items: ``moves`` are their ``(old start, new start)``. The
    confirmation sends back ``token``, which stands for the plan shown. ``published``: how many of
    them are; ``note``: why the plan is asked about again, a notice and not a clash."""
    old, new = (start.astimezone(tz) for start in min(moves))
    head = f"Move {mover.count(len(moves))}: {move_text(old, new)}"
    if warnings:
        head += f" · {counted(len(warnings), 'warning')}"
    return json_reply(
        {
            "needs_confirm": True,
            "shift": True,
            "strong": strong,
            "head": head,
            "warnings": warnings,
            "note": note,
            "published": published,
            "token": token,
        },
        409,
    )


def refuse(errors, *, stale=False):
    if stale:
        raise StaleRefusal(errors[0] if errors else "Someone changed this. Nothing was saved.")
    return json_reply(
        {"error": errors[0] if errors else "Refused.", "errors": list(errors), "stale": stale},
        409 if stale else 400,
    )
