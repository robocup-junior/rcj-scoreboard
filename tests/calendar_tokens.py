"""Build the displayed token map for calendar command test clients.

Tests of missing/stale tokens send their payloads directly, without this convenience helper.
"""


def displayed_tokens(user, tournament):
    """The tokens a page holds for ``user``: only what the calendar dataset carries, as
    ``calendar_core.js`` post() sends them. Cancelled and hidden internal matches are not in it."""
    from core.calendar.page import build_calendar_data
    from core.mixins import staff_snapshot

    data = build_calendar_data(tournament, staff_snapshot(user, tournament))
    tokens = {
        f"{m['kind']}:{m['id']}": m["token"] for m in data["matches"] + data.get("unplaced", [])
    }
    tokens.update({f"event:{e['id']}": e["token"] for e in data["events"]})
    return tokens


def with_tokens(payload, client, url):
    """``payload`` plus the tokens that the page of ``client``'s user holds for the tournament in ``url``.

    Only the calendar dataset's tokens are sent, as the browser does, so a command that asks for
    the token of a row the page cannot have fails here as it would for a person. Tests of missing
    or stale tokens build their payload directly.
    """
    from django.contrib.auth import get_user_model
    from django.urls import resolve

    from core.models import Tournament

    data = dict(payload)
    user_id = client.session.get("_auth_user_id")
    if user_id is None:
        return data
    user = get_user_model().objects.get(pk=user_id)
    tournament = Tournament.objects.get(slug=resolve(url).kwargs["slug"])
    tokens = displayed_tokens(user, tournament)
    data.setdefault("tokens", tokens)
    if data.get("event") and "token" not in data and f"event:{data['event']}" in tokens:
        data["token"] = tokens[f"event:{data['event']}"]
    return data
