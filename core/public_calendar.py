"""The read-only calendar (#178): the public dashboard, a league's public page and a team's portal.

Built only from what the public or the team may see, never from the staff calendar's data:
published matches as published (``soccer.published``), runs of Rescue stages that are not drafts,
and published calendar items as published (``core.team_events``; for the public only the
``public`` ones that are not cancelled). No people, links, hours, conflicts or staff text: an item
carries what its pop-up shows (what, when, where, teams or league, cancelled, a result). The dict
has the keys of ``core.calendar_page`` that ``static/js/calendar_app.js`` reads, so the same
script draws it in its read-only mode (``templates/calendar/_readonly.html``).
"""

from __future__ import annotations

import zoneinfo

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone

from core.calendar_feed import FeedContext, minutes
from core.calendar_page import DEFAULT_FROM, DEFAULT_TO, DISCIPLINES, event_days, list_days
from core.event_categories import categories_of
from core.models import Field, Stage, Team
from core.numbering import natural_name_key
from core.team_events import event_league_ids, events_for_team, public_events
from core.team_events_feed import scope_of, segments
from rescue.models import RescueRun
from soccer.calendar_feed import group_label
from soccer.models import Match
from soccer.published import published_view
from soccer.scheduling import effective_match_duration


def public_data(tournament, *, league=None) -> dict:
    """What the public sees of the whole tournament, or of ``league`` only."""
    leagues = [league] if league is not None else list(tournament.leagues.all())
    matches = [
        m
        for m in _published_matches(Match.objects.filter(stage__league__in=leagues))
        if m.status != Match.Status.CANCELLED
    ]
    runs = _runs(RescueRun.objects.filter(stage__league__in=leagues)).exclude(
        status=RescueRun.Status.CANCELLED
    )
    events = public_events(tournament)
    if league is not None:
        all_leagues = list(tournament.leagues.all())
        events = [
            e
            for e in events
            if league.pk
            in event_league_ids(
                e, leagues=all_leagues, team_league_ids={t.league_id for t in e.teams.all()}
            )
        ]
    return _build(tournament, matches, runs, events)


def team_data(team) -> dict:
    """What ``team`` sees of its own schedule: its matches, runs and calendar items, cancelled
    ones included (the team is told), never another team's."""
    tournament = team.league.tournament
    matches = [
        m
        for m in _published_matches(
            Match.objects.filter(stage__league=team.league).filter(
                Q(published_snapshot__home_team=team.pk)
                | Q(published_snapshot__away_team=team.pk)
                | Q(published_snapshot__isnull=True, home_team=team)
                | Q(published_snapshot__isnull=True, away_team=team)
            )
        )
        if team.pk in (m.home_team_id, m.away_team_id)
    ]
    runs = _runs(RescueRun.objects.filter(team=team, stage__league=team.league))
    return _build(tournament, matches, runs, events_for_team(team, public=False))


def _published_matches(rows) -> list:
    return published_view(
        rows.published()
        .filter(is_bye=False)
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "stage_round",
            "home_team",
            "away_team",
        )
    )


def published_runs(rows):
    """The runs teams and the public may see: Rescue still gates them by the stage's draft
    status (core.visibility). The team calendar and the team's Coming up both read this."""
    return rows.exclude(stage__status=Stage.Status.DRAFT)


def _runs(rows):
    return published_runs(rows.filter(start_time__isnull=False)).select_related(
        "stage__league", "team", "round"
    )


def _match_item(match, ctx) -> dict | None:
    if match.scheduled_start is None or match.field_id is None:
        return None
    try:
        dur = int(effective_match_duration(match).total_seconds() // 60)
    except ObjectDoesNotExist:
        return None
    group_key, group = group_label(match)
    start = ctx.local(match.scheduled_start)
    reported = match.status in Match.REPORTED_STATUSES and match.home_goals is not None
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


def _run_item(run, ctx) -> dict:
    start = ctx.local(run.start_time)
    return {
        "id": run.pk,
        "kind": "run",
        "code": run.round.name if run.round_id else "Run",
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
        "dur": int(run.length.total_seconds() // 60),
        "table": run.field_id,
        "cancelled": run.status == RescueRun.Status.CANCELLED,
        # Never the score: Rescue shows it only for rounds the committee published.
        "result": "",
        **_READ_ONLY,
    }


def _event_item(event, ctx, cats) -> dict:
    first = cats.get(event.kind)
    cancelled = event.is_cancelled
    held = sorted(event.field_ids)
    return {
        "id": event.pk,
        "name": event.name,
        "kind": event.kind,
        "kindLabel": first.label if first else event.kind,
        "colour": first.colour if first else "",
        "scheduling": event.scheduling,
        "venue": event.is_venue,
        "info": event.is_info,
        "scope": scope_of(event),
        "segments": segments(ctx, event.starts_at, event.ends_at),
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
    items = [i for i in (_match_item(m, ctx) for m in matches) if i is not None]
    items += [_run_item(r, ctx) for r in runs]
    shown = [_event_item(e, ctx, cats) for e in events]
    shown = [e for e in shown if e["segments"]]
    items = [i for i in items if any(i["day"] == d.isoformat() for d in days)]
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
    data = {
        "tz": tournament.timezone,
        "archived": tournament.is_archived,
        "days": _days(days),
        "from": first,
        "to": min(1440, max(-(-last // 60) * 60, first + 60)),
        "disciplines": [{"key": k, "label": label} for k, label in DISCIPLINES if k in present],
        "leagues": [
            {
                "id": lg.pk,
                "abbrev": lg.abbrev,
                "name": lg.name,
                "discipline": lg.league_type,
                "hue": (350 + index * 47) % 360,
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
    data["list_html"] = render_to_string("calendar/_readonly_list.html", {"rows": list_days(data)})
    return data


def _days(days) -> list[dict]:
    return [
        {"date": d.isoformat(), "short": f"{d:%a} {d.day} {d:%b}", "full": f"{d:%A} {d.day} {d:%B}"}
        for d in days
    ]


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
    days = _days(event_days(tournament))
    dates = [d["date"] for d in days]
    today = timezone.localdate(timezone=zoneinfo.ZoneInfo(tournament.timezone)).isoformat()
    day = today if today in dates else (dates[0] if dates else "tour")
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
