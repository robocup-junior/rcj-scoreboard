"""The read-only calendar (#178): the public dashboard, a league's public page and a team's portal.

Built only from what the public or the team may see, never from the staff calendar's data:
published matches as published (``soccer.publish.snapshot``), runs of Rescue stages that are not drafts,
and published calendar items as published (``core.team_events.display``; for the public only the
``public`` ones that are not cancelled). No people, links, hours, conflicts or staff text: an item
carries what its pop-up shows (what, when, where, teams or league, cancelled, a result). The dict
has the keys of ``core.calendar.page`` that ``static/js/calendar_app.js`` reads, so the same
script draws it in its read-only mode (``templates/calendar/_readonly.html``).
"""

from __future__ import annotations

from django.template.loader import render_to_string

from core.calendar.feed import FeedContext, published
from core.calendar.hours import tournament_days
from core.calendar.page import (
    DEFAULT_FROM,
    DEFAULT_TO,
    column,
    day_list,
    default_day,
    league_hue,
    list_days,
)
from core.models import Field, Team
from core.numbering import natural_name_key
from core.roles import Sport
from core.team_events.categories import categories_of
from core.team_events.display import events_for_team, public_events
from core.team_events.feed import scope_of, segments
from core.team_events.service import event_league_ids


def public_data(tournament, *, league=None) -> dict:
    """The public feed, including the calendar's pre-rendered list view."""
    return _with_list(public_items(tournament, leagues=None if league is None else [league]))


def public_items(tournament, *, leagues=None) -> dict:
    """What the public sees of the whole tournament, or of ``leagues`` only. Then every
    calendar item also lists the ids of the chosen leagues it touches (``touches``)."""
    chosen = leagues
    leagues = list(tournament.leagues.all()) if chosen is None else chosen
    entries = [e for e in published(leagues=leagues) if not e.cancelled]
    events = public_events(tournament)
    touches = {}
    if chosen is not None:
        all_leagues = list(tournament.leagues.all())
        ids = {lg.pk for lg in chosen}
        for e in events:
            team_league_ids = {t.league_id for t in e.teams.all()}
            if hit := ids & event_league_ids(
                e, leagues=all_leagues, team_league_ids=team_league_ids
            ):
                touches[e.pk] = hit
        events = [e for e in events if e.pk in touches]
    data = _build(tournament, entries, events)
    for item in data["events"]:
        if item["id"] in touches:
            item["touches"] = sorted(touches[item["id"]])
    return data


def team_data(team) -> dict:
    """What ``team`` sees of its own schedule: its matches, runs and calendar items, cancelled
    ones included (the team is told), never another team's."""
    tournament = team.league.tournament
    events = events_for_team(team, public=False)
    return _with_list(_build(tournament, published(team=team), events))


def _entry_item(entry, ctx) -> dict:
    return {
        **entry.card(),
        **entry.slot(ctx),
        "dur": entry.minutes,
        "cancelled": entry.cancelled,
        "result": entry.result,
        **_READ_ONLY,
    }


def _event_item(event, ctx, cats, known) -> dict:
    first = cats.get(event.kind)
    cancelled = event.is_cancelled
    held = sorted(event.field_ids)
    return {
        "id": event.pk,
        "name": event.name,
        "kind": event.kind,
        "kindLabel": first.label if first else event.kind,
        "colour": first.colour if first else "",
        "venue": event.is_venue,
        "scope": scope_of(event),
        # The public calendar has the tournament's days only, as for matches and runs below.
        "segments": [s for s in segments(ctx, event.starts_at, event.ends_at) if s["day"] in known],
        # A cancelled item blocks no location; it waits in the Calendar items lane.
        "held": [] if cancelled else held,
        "locations": held,
        "table": held[0] if held else None,
        "tables": [],
        "cancelled": cancelled,
        **_READ_ONLY,
    }


#: Nothing on the read-only calendar moves, opens a page or names who runs it.
_READ_ONLY = {"edit": False, "url": None, "people": [], "pending": False, "pub": "published"}


def _build(tournament, entries, events) -> dict:
    days = tournament_days(tournament)
    ctx = FeedContext(tournament=tournament, staff=None, visible_leagues=[], days=days)
    cats = {c.key: c for c in categories_of(tournament)}
    items = [_entry_item(e, ctx) for e in entries if e.start and e.field]
    known = {d.isoformat() for d in days}
    shown = [_event_item(e, ctx, cats, known) for e in events]
    shown = [e for e in shown if e["segments"]]
    # By published time: the live order would hint at an unpublished move.
    shown.sort(key=lambda e: (e["segments"][0]["day"], e["segments"][0]["start"], e["id"]))
    items = [i for i in items if i["day"] in known]
    items.sort(key=lambda i: (i["day"], i["start"], i["table"]))
    table_ids = {i["table"] for i in items} | {t for e in shown for t in e["locations"]}
    all_leagues = list(tournament.leagues.order_by("order", "abbrev"))
    team_ids = {i[k] for i in items for k in ("homeTeam", "awayTeam") if i[k]}
    team_ids |= {t for e in shown for t in e["scope"]["teams"]}
    spans = [(i["start"], i["start"] + i["dur"]) for i in items]
    spans += [(s["start"], s["end"]) for e in shown for s in e["segments"]]
    first = min((a for a, _ in spans), default=DEFAULT_FROM)
    last = max((b for _, b in spans), default=DEFAULT_TO)
    first = (first // 60) * 60
    present = {lg.league_type for lg in all_leagues}
    return _payload(
        tournament,
        archived=tournament.is_archived,
        disciplines=[
            {"key": k, "label": label} for k, label in Sport.ordered_choices() if k in present
        ],
        leagues=[
            {
                "id": lg.pk,
                "abbrev": lg.abbrev,
                "name": lg.name,
                "discipline": lg.league_type,
                "hue": league_hue(index),
                "slot": 15,
                "anchors": {},
                "editable": False,
            }
            for index, lg in enumerate(all_leagues)
        ],
        teams=[
            {"id": pk, "name": name, "league": league_id}
            for pk, name, league_id in Team.objects.filter(pk__in=team_ids)
            .order_by("name")
            .values_list("pk", "name", "league_id")
        ],
        tables=_tables(table_ids),
        matches=items,
        events=shown,
        **{"from": first, "to": min(1440, max(-(-last // 60) * 60, first + 60))},
    )


def _payload(tournament, **parts) -> dict:
    """The calendar's dict as ``static/js/calendar_app.js`` reads it, empty and read-only but
    for ``parts``."""
    lists = ("leagues", "teams", "tables", "matches", "unplaced", "events", "disciplines", "stages")
    return {
        **{key: [] for key in lists},
        "days": day_list(tournament, tournament_days(tournament)),
        "tz": tournament.timezone,
        "from": DEFAULT_FROM,
        "to": DEFAULT_TO,
        "canAdd": False,
        "canPaint": False,
        "by": "location",
        **parts,
    }


def _with_list(data):
    data["list_html"] = render_to_string("calendar/_readonly_list.html", {"rows": list_days(data)})
    return data


def _tables(ids) -> list[dict]:
    order = {group: index for index, group in enumerate(Field.Group.values)}
    fields = sorted(
        Field.objects.filter(pk__in=ids), key=lambda f: (order[f.group], natural_name_key(f))
    )
    return [
        {**column(f.pk, f.name, f.group, f.get_group_display()), "short": f.short_name}
        for f in fields
    ]


def page_context(tournament, data_url: str) -> dict:
    """The page's part of the read-only calendar (``calendar/_readonly.html``): the days and the
    first state. The items come from ``data_url`` (a view answering ``public_data`` or
    ``team_data``), so building the page reads no item."""
    data = _payload(tournament, urls={"data": data_url})
    return {
        "data": data,
        "state": {
            "view": "calendar",
            "level": "every",
            "day": default_day(tournament, [d["date"] for d in data["days"]]),
            "chips": {},
            "teams": [],
            "hideOthers": False,
        },
    }
