"""Build the displayed token map for calendar command test clients.

Tests of missing/stale tokens send their payloads directly, without this convenience helper.
"""


def displayed_tokens(user, tournament):
    """The tokens a page holds for ``user``: only what the calendar dataset carries, as
    ``calendar_app.js`` post() sends them. Cancelled and hidden internal matches are not in it."""
    from core.calendar_page import build_calendar_data
    from core.mixins import staff_snapshot

    data = build_calendar_data(tournament, staff_snapshot(user, tournament))
    tokens = {f"match:{m['id']}": m["token"] for m in data["matches"] + data.get("unplaced", [])}
    tokens.update({f"event:{e['id']}": e["token"] for e in data["events"]})
    return tokens


def with_tokens(payload):
    from core.concurrency import token_for
    from core.team_event_models import TeamEvent
    from soccer.models import Match

    data = dict(payload)
    data.setdefault(
        "tokens",
        {
            **{f"match:{m.pk}": token_for(m) for m in Match.objects.all()},
            **{f"event:{e.pk}": token_for(e) for e in TeamEvent.objects.all()},
        },
    )
    if data.get("event") and "token" not in data:
        item = TeamEvent.objects.filter(pk=data["event"]).first()
        if item:
            data["token"] = token_for(item)
    return data
