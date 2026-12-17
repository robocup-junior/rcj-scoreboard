"""The read-only calendar (#178): the public dashboard, a league's public page and a team's portal.

Built only from what the public or the team may see, never from the staff calendar's data:
published matches as published (``soccer.publish.snapshot``), runs of Rescue stages that are not drafts,
and published calendar items as published (``core.team_events.service``; for the public only the
``public`` ones that are not cancelled). No people, links, hours, conflicts or staff text: an item
carries what its pop-up shows (what, when, where, teams or league, cancelled, a result). The dict
has the keys of ``core.calendar.page`` that ``static/js/calendar_app.js`` reads, so the same
script draws it in its read-only mode (``templates/calendar/_readonly.html``).
"""

from __future__ import annotations

from django.core.exceptions import ObjectDoesNotExist
from django.template.loader import render_to_string

from core.calendar.feed import FeedContext, minutes
from core.calendar.page import (
    DEFAULT_FROM,
    DEFAULT_TO,
    DISCIPLINES,
    day_list,
    default_day,
    event_days,
    league_hue,
    list_days,
)
from core.models import Field, Team
from core.numbering import natural_name_key
from core.team_events.categories import categories_of
from core.team_events.display import events_for_team, public_events
from core.team_events.feed import scope_of, segments
from core.team_events.service import event_league_ids
from core.teams.schedule import published_runs, team_matches
from rescue.models import RescueRun
from rescue.rules.service import time_limits
from soccer.calendar.feed import group_label
from soccer.models import Match
from soccer.publish.snapshot import published_view
from soccer.schedule.timing import effective_match_duration


def public_data(tournament, *, league=None) -> dict:
    """The public feed, including the calendar's pre-rendered list view."""
    return _with_list(public_items(tournament, leagues=None if league is None else [league]))


def public_items(tournament, *, leagues=None) -> dict:
    """What the public sees of the whole tournament, or of ``leagues`` only. Then every
    calendar item also lists the ids of the chosen leagues it touches (``touches``)."""
    chosen = leagues
    leagues = list(tournament.leagues.all()) if chosen is None else chosen
    matches = [
        m
        for m in _published_matches(Match.objects.filter(stage__league__in=leagues))
        if m.status != Match.Status.CANCELLED
    ]
    runs = _runs(RescueRun.objects.filter(stage__league__in=leagues))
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
    data = _build(tournament, matches, runs, events)
    for item in data["events"]:
        if item["id"] in touches:
            item["touches"] = sorted(touches[item["id"]])
    return data


def team_data(team) -> dict:
    """What ``team`` sees of its own schedule: its matches, runs and calendar items, cancelled
    ones included (the team is told), never another team's."""
    tournament = team.league.tournament
    matches = team_matches(team, *_MATCH_RELATED)
    runs = _runs(RescueRun.objects.filter(team=team, stage__league=team.league))
    return _with_list(_build(tournament, matches, runs, events_for_team(team, public=False)))


_MATCH_RELATED = (
    "stage__league__tournament__schedule_template",
    "stage__league__schedule_overrides",
    "stage_round",
    "home_team",
    "away_team",
)


def _published_matches(rows) -> list:
    return published_view(rows.published().filter(is_bye=False).select_related(*_MATCH_RELATED))


def _runs(rows):
    return published_runs(rows.filter(start_time__isnull=False)).select_related(
        "stage__league", "team", "round", "map"
    )


def _played_pairs(matches) -> dict:
    """The working teams of the reported matches that have a snapshot. A result belongs to the
    teams that played it, which differ from the published teams after an unpublished swap."""
    ids = [
        m.pk
        for m in matches
        if m.published_snapshot is not None and m.status in Match.REPORTED_STATUSES
    ]
    if not ids:
        return {}
    rows = Match.objects.filter(pk__in=ids).values_list("pk", "home_team_id", "away_team_id")
    return {pk: (home, away) for pk, home, away in rows}


def _match_item(match, ctx, played) -> dict | None:
    if match.scheduled_start is None or match.field_id is None:
        return None
    try:
        dur = int(effective_match_duration(match).total_seconds() // 60)
    except ObjectDoesNotExist:
        return None
    group_key, group = group_label(match)
    start = ctx.local(match.scheduled_start)
    pair = (match.home_team_id, match.away_team_id)
    reported = (
        match.status in Match.REPORTED_STATUSES
        and match.home_goals is not None
        and played.get(match.pk, pair) == pair
    )
    return {
        "id": match.pk,
        "kind": "match",
        "code": match.code or f"Match {match.sequence}",
        "league": match.stage.league_id,
        "stage": match.stage_id,
        "group": group,
        "groupKey": group_key,
        "home": match.public_home_label,
        "away": match.public_away_label,
        "homeTeam": match.home_team_id,
        "awayTeam": match.away_team_id,
        "day": start.date().isoformat(),
        "start": minutes(start),
        "dur": dur,
        "table": match.field_id,
        "cancelled": match.status == Match.Status.CANCELLED,
        "result": f"{match.home_goals} : {match.away_goals}" if reported else "",
        **_READ_ONLY,
    }


def _run_item(run, ctx, limits) -> dict:
    start = ctx.local(run.start_time)
    return {
        "id": run.pk,
        "kind": "run",
        "code": f"#{run.reference}" + (f" · {run.round.name}" if run.round_id else ""),
        "league": run.stage.league_id,
        "stage": run.stage_id,
        "group": f"{run.stage.league.abbrev} {run.stage.name}",
        "groupKey": f"run-s{run.stage_id}",
        "home": run.team.name if run.team_id else "No team",
        "away": "",
        "homeTeam": run.team_id,
        "awayTeam": None,
        "day": start.date().isoformat(),
        "start": minutes(start),
        "dur": int(run.length_with(limits[run.stage_id]).total_seconds() // 60),
        "table": run.field_id,
        # Never the score: Rescue shows it only for rounds the committee published.
        "result": "",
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


def _build(tournament, matches, runs, events) -> dict:
    days = event_days(tournament)
    ctx = FeedContext(tournament=tournament, staff=None, visible_leagues=[], days=days)
    cats = {c.key: c for c in categories_of(tournament)}
    played = _played_pairs(matches)
    items = [i for i in (_match_item(m, ctx, played) for m in matches) if i is not None]
    runs = list(runs)
    limits = time_limits({r.stage_id for r in runs})
    items += [_run_item(r, ctx, limits) for r in runs]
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
    return {
        "tz": tournament.timezone,
        "archived": tournament.is_archived,
        "days": day_list(days),
        "from": first,
        "to": min(1440, max(-(-last // 60) * 60, first + 60)),
        "disciplines": [{"key": k, "label": label} for k, label in DISCIPLINES if k in present],
        "leagues": [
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
        "teams": [
            {"id": pk, "name": name, "league": league_id}
            for pk, name, league_id in Team.objects.filter(pk__in=team_ids)
            .order_by("name")
            .values_list("pk", "name", "league_id")
        ],
        "tables": _tables(table_ids),
        "matches": items,
        "unplaced": [],
        "events": shown,
        "stages": [],
        "canAdd": False,
        "canPaint": False,
        "by": "location",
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
        {
            "id": f.pk,
            "name": f.name,
            "short": f.short_name,
            "group": f.group,
            "groupLabel": f.get_group_display(),
            "badge": "",
            "test": False,
            "leagues": [],
            "windows": {},
            "paintable": False,
        }
        for f in fields
    ]


def page_context(tournament, data_url: str) -> dict:
    """The page's part of the read-only calendar (``calendar/_readonly.html``): the days and the
    first state. The items come from ``data_url`` (a view answering ``public_data`` or
    ``team_data``), so building the page reads no item."""
    days = day_list(event_days(tournament))
    day = default_day(tournament, [d["date"] for d in days])
    return {
        "data": {
            **{k: [] for k in ("leagues", "teams", "tables", "matches", "unplaced", "events")},
            **{"disciplines": [], "stages": [], "days": days, "tz": tournament.timezone},
            **{"from": DEFAULT_FROM, "to": DEFAULT_TO, "canAdd": False, "canPaint": False},
            "by": "location",
            "urls": {"data": data_url},
        },
        "state": {
            "view": "calendar",
            "level": "every",
            "day": day,
            "chips": {},
            "teams": [],
            "hideOthers": False,
        },
    }
