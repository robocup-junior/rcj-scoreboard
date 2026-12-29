"""The data behind the tournament calendar page: one plain dict, rendered twice.

The page draws the grid in the browser (``static/js/calendar_grid.js``) from this dict, and the
server renders the list view from the same dict, so the two never disagree about what is on the
calendar. Nothing here writes; the moves go through ``core.views.calendar_match_api`` and
``core.views.calendar_event_api``.

The items come from the providers each app registers (``core.calendar.feed``): matches and runs
in ``matches`` (``kind`` tells them apart), calendar items in ``events``. This module reads the
tournament's days, leagues and locations and imports no sport app. What the caller sees is cut
to their leagues: a league, and its matches and runs, need ``Cap.SCHEDULE_VIEW`` in it. Times are
minutes after local midnight on an ISO day, in the tournament's zone.
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections import defaultdict

from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext, pgettext

from core.calendar import feed as calendar_feed
from core.calendar.filters import HIDE
from core.calendar.hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.fields import types as field_types
from core.models import OTHER_TABLE_TYPE, Field, FieldType
from core.numbering import natural_name_key
from core.roles import Cap
from core.team_events.models import TeamEvent

#: Disciplines in the order they are listed everywhere (``TeamEvent.Discipline``).
DISCIPLINES = [(value, label) for value, label in TeamEvent.Discipline.choices]
DEFAULT_FROM = DEFAULT_DAY_START.hour * 60
DEFAULT_TO = DEFAULT_DAY_END.hour * 60
#: Minutes added around the tables' playing times in the grid's range, so it can be dropped on.
RANGE_MARGIN = 60


def event_days(tournament) -> list[datetime.date]:
    first, last = tournament.start_date, tournament.end_date
    return [first + datetime.timedelta(days=n) for n in range((last - first).days + 1)]


def day_list(days, tz_name: str, outside=frozenset()) -> list[dict]:
    """The days as the calendar's script reads them (``data["days"]``). A day in ``outside`` is
    not a tournament day but holds a placed item: it is listed and marked ``outside``. ``zone``
    is the zone's name at noon, because summer time starts and ends at night."""
    noon = datetime.time(12, tzinfo=zoneinfo.ZoneInfo(tz_name))
    out = []
    for d in days:
        row = {
            "date": d.isoformat(),
            "short": date_format(d, pgettext("date format", "D j M")),
            "full": date_format(d, pgettext("date format", "l j F")),
            "zone": f"{datetime.datetime.combine(d, noon):%Z}",
        }
        if d in outside:
            row["outside"] = True
            row["full"] = gettext("%(day)s (outside the tournament dates)") % {"day": row["full"]}
        out.append(row)
    return out


def outside_days(tournament_days, placed, events) -> set[datetime.date]:
    """The days of placed matches, runs and calendar items that are not tournament days."""
    held = {item["day"] for item in placed} | {
        seg["day"] for event in events for seg in event["segments"]
    }
    known = {d.isoformat() for d in tournament_days}
    return {datetime.date.fromisoformat(day) for day in held if day and day not in known}


def league_hue(index: int) -> int:
    """The colour of the league at ``index`` in page order: the same on every calendar."""
    return (350 + index * 47) % 360


def default_day(tournament, dates: list[str]) -> str:
    """One day by default: today during the tournament, else its first day."""
    today = timezone.localdate(timezone=zoneinfo.ZoneInfo(tournament.timezone)).isoformat()
    return today if today in dates else (dates[0] if dates else "tour")


class CalendarData:
    """Builds the dict for one tournament and one caller (``staff``)."""

    def __init__(self, tournament, staff, shortfalls=None, *, without=frozenset()):
        self.tournament = tournament
        self.staff = staff
        self.without = without
        self.shortfalls = shortfalls
        self.days = event_days(tournament)
        self.slug = tournament.slug

    def _url(self, name, **kwargs):
        return reverse(name, kwargs={"slug": self.slug, **kwargs})

    # --- the parts ----------------------------------------------------------------------

    def leagues(self):
        all_leagues = list(
            self.tournament.leagues.select_related("schedule_overrides").order_by("order", "abbrev")
        )
        self.all_leagues = all_leagues
        self.visible = [lg for lg in all_leagues if Cap.SCHEDULE_VIEW in self.staff.caps(lg)]
        self.visible_ids = {lg.pk for lg in self.visible}
        hours = self._hours()
        by_id = {f.pk: f for f in self._fields}
        out = []
        for index, league in enumerate(all_leagues):
            if league.pk not in self.visible_ids:
                continue
            usable = [
                by_id[f["id"]]
                for f in self._fields_raw
                if f["group"] == Field.group_for(league)
                and (not f["leagues"] or league.pk in f["leagues"])
                and not by_id[f["id"]].is_test
            ]
            opens = {
                day.isoformat(): [
                    start for field in usable for start, _end in hours.placement(field, league, day)
                ]
                for day in self.days
            }
            out.append(
                {
                    "id": league.pk,
                    "abbrev": league.abbrev,
                    "name": league.name,
                    "discipline": league.league_type,
                    "hue": league_hue(index),
                    **calendar_feed.league_grid(league, opens),
                    "editable": Cap.SCHEDULE_EDIT in self.staff.caps(league),
                }
            )
        return out

    def _hours(self):
        """The hours of every table, read once (core.calendar.hours)."""
        if getattr(self, "_hours_cache", None) is None:
            from core.calendar.hours import TournamentHours

            self._hours_cache = TournamentHours(
                self.tournament, self._fields, leagues=getattr(self, "all_leagues", None)
            )
        return self._hours_cache

    def _load_fields(self):
        order = {group: index for index, group in enumerate(Field.Group.values)}
        fields = list(Field.for_items(self.tournament).prefetch_related("leagues"))
        fields.sort(key=lambda f: (order[f.group], natural_name_key(f)))
        self._fields = fields
        self._fields_raw = [
            {"id": f.pk, "group": f.group, "leagues": [lg.pk for lg in f.leagues.all()]}
            for f in fields
        ]

    def tables(self, holding=frozenset()):
        """The location columns the caller sees; ``holding`` (ids of locations a shown calendar
        item sits on) are always kept, so no item points at a missing column."""
        from core.views.calendar import may_write_field

        def paintable(field):
            return not self.tournament.is_archived and may_write_field(
                self.staff, field, self.tournament
            )

        hours = self._hours()
        out = []
        # A location serving no league serves every league of its group: shown when the caller
        # sees one of them, or may set its hours (before any league of its group exists). Shared
        # venue spaces (``Field.SHARED_GROUPS``: rooms, other locations) are shown to everyone.
        shown_groups = {Field.group_for(lg) for lg in self.visible}
        for field in self._fields:
            served = [lg.pk for lg in field.leagues.all()]
            may_paint = None
            if field.pk not in holding:
                if served and not set(served) & self.visible_ids:
                    continue
                if (
                    not served
                    and field.group not in Field.SHARED_GROUPS
                    and field.group not in shown_groups
                ):
                    may_paint = paintable(field)
                    if not may_paint:
                        continue
            windows = defaultdict(list)
            for day in self.days:
                spans = hours.windows(field, day)
                if spans or hours.decided(field, day):
                    windows[day.isoformat()] = []
                for start, end in spans:
                    windows[day.isoformat()].append(
                        [start.hour * 60 + start.minute, end.hour * 60 + end.minute]
                    )
            out.append(
                {
                    "id": field.pk,
                    "name": field.name,
                    "short": field.short_name,
                    "group": field.group,
                    "groupLabel": field.get_group_display(),
                    "badge": (
                        field.get_table_type_display()
                        if field.group in Field.TYPED_GROUPS
                        and field.table_type != OTHER_TABLE_TYPE
                        else ""
                    ),
                    "test": bool(getattr(field, "is_test", False)),
                    "leagues": served,
                    "windows": dict(windows),
                    # Painting playing times (W-11): the page may offer it for this table.
                    "paintable": paintable(field) if may_paint is None else may_paint,
                    "digest": hours.digest(field),
                }
            )
        return out

    def type_choices(self) -> list[dict]:
        """Every field type of the tournament for the Field types filter, used or not: the
        soccer types and Other, then the rescue types."""
        return [
            {"code": code, "name": name, "group": group}
            for group in (FieldType.Group.SOCCER, FieldType.Group.RESCUE)
            for code, name in field_types.choices(self.tournament, group)
        ]

    def teams(self):
        from core.models import Team

        return [
            {"id": pk, "name": name, "league": league_id}
            for pk, name, league_id in Team.objects.filter(league__in=self.visible)
            .order_by("name")
            .values_list("pk", "name", "league_id")
        ]

    def window(self, matches, events, tables):
        """The shared vertical range: whole hours around the tables' playing times plus a margin,
        so a move does not change it and the grid does not jump. Anything outside that (a match
        or an event placed beyond the margin) widens it, so nothing is cut off."""
        low, high = None, None

        def take(a, b):
            nonlocal low, high
            low = a if low is None else min(low, a)
            high = b if high is None else max(high, b)

        for table in tables:
            for spans in table["windows"].values():
                for a, b in spans:
                    take(a, b)
        if low is not None:
            low, high = low - RANGE_MARGIN, high + RANGE_MARGIN
        for item in matches:
            if item["start"] is not None:
                take(item["start"], item["start"] + item["dur"])
        for event in events:
            for seg in event["segments"]:
                take(seg["start"], seg["end"])
        if low is None:
            return DEFAULT_FROM, DEFAULT_TO
        first = max(0, (low // 60) * 60)
        last = min(1440, -(-high // 60) * 60)
        return first, max(last, first + 60)

    def urls(self):
        return {
            "data": self._url("tournament:calendar_data"),
            "marks": self._url("tournament:calendar_marks"),
            "move": self._url("tournament:calendar_move"),
            "swap": self._url("tournament:calendar_swap"),
            "shift": self._url("tournament:calendar_shift"),
            "unplace": self._url("tournament:calendar_unplace"),
            "importance": self._url("tournament:calendar_importance"),
            "resolve": self._url("tournament:calendar_resolve"),
            "publish": self._url("tournament:calendar_publish"),
            "publishPreview": self._url("tournament:calendar_publish_preview"),
            "eventMove": self._url("tournament:calendar_event_move"),
            "eventNew": self._url("tournament:team_event_create"),
            "eventEditTemplate": self._url("tournament:team_event_edit", pk=0).replace(
                "/0/", "/{id}/"
            ),
            "paint": self._url("tournament:calendar_paint"),
            "reminders": self._url("tournament:calendar_reminders"),
            "moveColumn": self._url("tournament:calendar_move_column"),
        }

    def context(self) -> calendar_feed.FeedContext:
        return calendar_feed.FeedContext(
            tournament=self.tournament,
            staff=self.staff,
            visible_leagues=self.visible,
            all_leagues=self.all_leagues,
            locations=self._fields_raw,
            days=self.days,
            shortfalls=self.shortfalls,
            without=self.without,
        )

    def build(self) -> dict:
        self._load_fields()
        leagues = self.leagues()
        ctx = self.context()
        # ``{provider key: items}`` from every registered provider (``core.calendar.feed``).
        feed = {provider.key: provider.items(ctx) for provider in calendar_feed.providers()}
        events = feed.pop("event", [])
        tables = self.tables(
            holding={pk for e in events for pk in [*e["held"], e["table"]] if pk is not None}
        )
        # Matches and runs share the grid; one without a day waits in the tray.
        items = [item for key in sorted(feed) for item in feed[key]]
        placed = [item for item in items if item["day"] is not None]
        unplaced = [item for item in items if item["day"] is None]
        # A day outside the tournament dates that holds something is shown too, marked, and its
        # items look out of place (``outside``) until they are moved into the tournament.
        outside = outside_days(self.days, placed, events)
        for item in placed:
            if datetime.date.fromisoformat(item["day"]) in outside:
                item["outside"] = True
        first, last = self.window(placed, events, tables)
        can_add = Cap.TOURNAMENT_SETTINGS in self.staff.caps() or any(
            lg["editable"] for lg in leagues
        )
        present = {lg["discipline"] for lg in leagues}
        shown = {t["id"] for t in tables}
        return {
            "tz": self.tournament.timezone,
            "archived": self.tournament.is_archived,
            "days": day_list(sorted({*self.days, *outside}), self.tournament.timezone, outside),
            "from": first,
            "to": last,
            "disciplines": [
                {"key": value, "label": label} for value, label in DISCIPLINES if value in present
            ],
            "leagues": leagues,
            "teams": self.teams(),
            "tables": tables,
            # The Field types filter: every type, and the type of each shown location (rooms have
            # none). Show by People or Team keeps both while its columns are not locations.
            "fieldTypes": self.type_choices(),
            "locationTypes": {
                f.pk: f.table_type for f in self._fields if f.pk in shown and f.table_type
            },
            "matches": placed,
            "unplaced": unplaced,
            "events": events,
            "stages": calendar_feed.stages(ctx),
            "canAdd": can_add and not self.tournament.is_archived,
            "canPaint": any(t["paintable"] for t in tables),
            "urls": self.urls(),
            "by": "location",
        }


def build_calendar_data(tournament, staff, shortfalls=None, *, without=frozenset()) -> dict:
    """``shortfalls``: the caller's ``RoleShortfalls``, if the page needs them again.
    ``without``: the calendar items a plan is about to replace (``FeedContext.without``)."""
    return CalendarData(tournament, staff, shortfalls, without=without).build()


# --- the Fields & rooms page (``core.views.locations``): locations and venue-wide items --------

#: Calendar item categories that concern the whole venue whoever they are for.
VENUE_ITEM_KINDS = frozenset({"ceremony", "award"})


def venue_wide(event: dict) -> bool:
    """A calendar item about the venue, not about teams: one for everyone, a venue kind (lunch,
    a block), an avoid or try-to-avoid block, or a ceremony; never one naming teams."""
    from core.team_events.models import AVOID, TRY_TO_AVOID

    scope = event["scope"]
    if scope["teams"]:
        return False
    return (
        scope["kind"] == "competition"
        or event["venue"]
        or event["scheduling"] in (AVOID, TRY_TO_AVOID)
        or event["kind"] in VENUE_ITEM_KINDS
    )


def type_line(table: dict) -> str:
    """The small type line under a column header on the Fields & rooms page: the field type
    without its sport ("1v1", "Line"), "room" for a room."""
    if table["group"] == Field.Group.ROOM:
        return gettext("room")
    words = table["badge"].split(" ", 1)
    if len(words) == 2 and words[0].casefold() in (Field.Group.SOCCER, Field.Group.RESCUE):
        return words[1]
    return table["badge"]


def venue_only(data: dict) -> dict:
    """The calendar data cut to the Fields & rooms page: every location column, the venue-wide
    calendar items (``venue_wide``, without the people running them) and no matches, runs, teams
    or team items, and no Show by copies (``base``). Its refreshes ask the data endpoint for the
    same cut (``?venue=1``)."""
    url = data["urls"]["data"]
    return {
        **{k: v for k, v in data.items() if k != "base"},
        "tables": [{**t, "typeLine": type_line(t)} for t in data["tables"]],
        "matches": [],
        "unplaced": [],
        "events": [{**e, "people": []} for e in data["events"] if venue_wide(e)],
        "teams": [],
        "stages": [],
        "canAdd": False,
        "venue": True,
        "by": "location",
        "urls": {**data["urls"], "data": url if "venue=1" in url else f"{url}?venue=1"},
    }


# --- a league's page (``core.views.league``): that league's part of the calendar -----------


def league_only(data: dict, league_id: int) -> dict:
    """The calendar data cut to a league's page: that league's matches, runs, teams and stages,
    the calendar items its calendar draws (``drawnFor``: for everyone, its discipline, the league,
    one of its teams or its referees or volunteers) and the locations it plays on or those use;
    no Show by copies (``base``). A league the caller does not see leaves nothing. Its refreshes
    ask the data endpoint for the same cut (``?league_page=<pk>``)."""
    league = next((lg for lg in data["leagues"] if lg["id"] == league_id), None)
    team_ids = {t["id"] for t in data["teams"] if t["league"] == league_id}

    def ours(event) -> bool:
        drawn = event["drawnFor"]
        return league is not None and (drawn is None or league_id in drawn)

    matches = [m for m in data["matches"] if m["league"] == league_id]
    events = [e for e in data["events"] if ours(e)]
    group = Field.LEAGUE_GROUPS[league["discipline"]] if league is not None else None
    used = {m["table"] for m in matches} | {t for e in events for t in e["locations"]}
    tables = [
        t
        for t in data["tables"]
        if t["id"] in used
        or (t["group"] == group and (not t["leagues"] or league_id in t["leagues"]))
    ]
    url = data["urls"]["data"]
    return {
        **{k: v for k, v in data.items() if k != "base"},
        "disciplines": [
            d
            for d in data["disciplines"]
            if league is not None and d["key"] == league["discipline"]
        ],
        "leagues": [league] if league is not None else [],
        "teams": [t for t in data["teams"] if t["id"] in team_ids],
        "tables": tables,
        "matches": matches,
        "unplaced": [m for m in data["unplaced"] if m["league"] == league_id],
        "events": events,
        "stages": [s for s in data["stages"] if s["league"] == league_id],
        "canPaint": any(t["paintable"] for t in tables),
        "leaguePage": league_id,
        "by": "location",
        "urls": {
            **data["urls"],
            "data": url if "league_page=" in url else f"{url}?league_page={league_id}",
        },
    }


def window_only(data: dict, days: str) -> dict:
    """The calendar data cut to the small calendar (``templates/calendar/_mini.html``): the
    matches, runs and calendar items of ``days`` (one day, or several comma-separated: the items
    of "Multiple times" side by side). Every column, league and team stays, so the window can
    move to any location; no Show by copies (``base``). Its refreshes ask the data endpoint for
    the same cut (``?window=<days>``)."""
    wanted = set(days.split(","))
    return {
        **{k: v for k, v in data.items() if k != "base"},
        "matches": [m for m in data["matches"] if m["day"] in wanted],
        "unplaced": [],
        "events": [e for e in data["events"] if any(s["day"] in wanted for s in e["segments"])],
        "by": "location",
        "window": days,
    }


# --- Show by People / Team (#553): the same items in other columns --------------------------

#: Show by Team without a team filter shows this many teams; the page asks to filter for more.
TEAM_COLUMNS = 12


def event_cards(event) -> list[dict]:
    """A calendar item as cards (one per day it runs) with the keys of a match card, so a
    person's or a team's column draws it as it draws a match: read only, ``kind`` ``"item"``."""
    leagues = event["scope"]["leagues"]
    return [
        {
            "id": event["id"],
            "kind": "item",
            "code": event["name"],
            "league": leagues[0] if leagues else None,
            "stage": None,
            "stageName": "",
            "group": event["name"],
            "groupKey": f"item-{event['id']}",
            "home": "",
            "away": "",
            "homeTeam": None,
            "awayTeam": None,
            "pending": False,
            "pub": event["pub"],
            "version": 0,
            "token": None,
            "done": False,
            "edit": False,
            "url": event["url"],
            "dur": seg["end"] - seg["start"],
            "day": seg["day"],
            "start": seg["start"],
            "scope": event["scope"],
            "colour": event["colour"],
            "people": event["people"],
            "copyOf": f"event:{event['id']}",
        }
        for seg in event["segments"]
    ]


class Copies:
    """Read-only copies of items in other columns (a person, a team): each copy has its own
    negative id and ``copyOf``, the key of the item it shows."""

    def __init__(self):
        self.items: list[dict] = []

    def add(self, item, column, **extra) -> None:
        self.items.append(
            {
                **item,
                "id": -(len(self.items) + 1),
                "table": column,
                "edit": False,
                "pending": False,
                "copyOf": item.get("copyOf") or f"{item['kind']}:{item['id']}",
                **extra,
            }
        )


def column(key, name, group, group_label, *, leagues=(), windows=None, paint=None) -> dict:
    """A column of the People or Team view, with the keys of a location column."""
    return {
        "id": key,
        "name": name,
        "short": name,
        "group": group,
        "groupLabel": group_label,
        "badge": "",
        "test": False,
        "leagues": list(leagues),
        "windows": windows or {},
        "paintable": paint is not None,
        "paintId": paint,
        "digest": "",
    }


def band_events(events, columns, covers) -> list[dict]:
    """The calendar items left after the cards: one for everyone is a band across every column,
    one ``covers`` gives columns for a band across those, any other waits in the Calendar items
    lane. None of them holds a column (its locations are not columns here)."""
    ids = [c["id"] for c in columns]
    out = []
    for event in events:
        tables = ids if event["scope"]["kind"] == "competition" else covers(event)
        out.append({**event, "held": [], "tables": tables})
    return out


def team_view(data: dict, state) -> dict:
    """The calendar with one column per team (``?by=team``): the teams of the leagues the
    filters do not hide, or only the picked teams; without a team filter at most
    ``TEAM_COLUMNS``, and ``teamNote`` says so. Matches, runs and the calendar items naming a
    team are cards in its column; items for a league or a discipline are bands across its
    teams."""
    leagues = {
        lg["id"]: lg
        for lg in data["leagues"]
        if HIDE not in (state.chip(f"d:{lg['discipline']}"), state.chip(f"l:{lg['id']}"))
    }
    order = {lid: index for index, lid in enumerate(leagues)}
    teams = sorted(
        (t for t in data["teams"] if t["league"] in leagues),
        key=lambda t: (order[t["league"]], t["name"].casefold()),
    )
    note = ""
    if state.teams:
        teams = [t for t in teams if t["id"] in state.teams]
    elif len(teams) > TEAM_COLUMNS:
        note = gettext(
            "Showing the first %(shown)s of %(total)s teams. "
            "Pick teams or hide leagues to see the others."
        ) % {"shown": TEAM_COLUMNS, "total": len(teams)}
        teams = teams[:TEAM_COLUMNS]
    columns = [
        column(
            f"team:{t['id']}",
            t["name"],
            f"league:{t['league']}",
            leagues[t["league"]]["name"],
            leagues=[t["league"]],
        )
        for t in teams
    ]
    shown = {t["id"] for t in teams}
    league_of = {t["id"]: t["league"] for t in teams}
    copies = Copies()
    for item in data["matches"]:
        for team in (item["homeTeam"], item["awayTeam"]):
            if team in shown:
                copies.add(item, f"team:{team}")
    rest = []
    for event in data["events"]:
        scope = event["scope"]
        named = [t for t in scope["teams"] if t in shown]
        # Its leagues and disciplines are bands (``covers``), next to the cards of its named
        # teams: an audience is the union of the three. Items only for teams not shown: left out.
        if not scope["teams"] or scope["leagues"] or scope["disciplines"]:
            rest.append(event)
        for team in named:
            for card in event_cards(event):
                copies.add(card, f"team:{team}")
    discipline = {lg["id"]: lg["discipline"] for lg in data["leagues"]}

    def covers(event):
        scope = event["scope"]
        return [
            f"team:{t}"
            for t in (x["id"] for x in teams)
            if t not in scope["teams"]  # a named team has the item as a card
            and (
                league_of[t] in scope["leagues"] or discipline[league_of[t]] in scope["disciplines"]
            )
        ]

    return {
        **data,
        "by": "team",
        "tables": columns,
        "matches": copies.items,
        "unplaced": [],
        # A named-team item covers no other column: its cards say it all (not the items lane).
        "events": band_events(
            [e for e in rest if not e["scope"]["teams"] or covers(e)], columns, covers
        ),
        "canPaint": False,
        "teamNote": note,
    }


def hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def list_days(data: dict) -> list[dict]:
    """The list view: per day, one chronological list of events, matches and blocked table
    ranges, each row with the data the filters need (``data-*`` on the row)."""
    tables = {t["id"]: t for t in data["tables"]}
    leagues = {lg["id"]: lg for lg in data["leagues"]}
    rows = defaultdict(list)
    for match in data["matches"]:
        table = tables.get(match["table"])
        rows[match["day"]].append(
            {
                "kind": match["kind"],
                "sort": (match["start"], 1),
                "start": match["start"],
                "end": match["start"] + match["dur"],
                "time": f"{hhmm(match['start'])}-{hhmm(match['start'] + match['dur'])}",
                "title": match["code"],
                "detail": f"{match['home']} - {match['away']}" if match["away"] else match["home"],
                "where": table["name"] if table else gettext("No field"),
                "league": leagues[match["league"]]["abbrev"],
                "hue": leagues[match["league"]]["hue"],
                "id": match["id"],
                "item": f"{match['kind']}:{match['id']}",
                "url": match["url"],
                "selectable": match["edit"],
                "data": match,
            }
        )
    for event in data["events"]:
        for seg in event["segments"]:
            rows[seg["day"]].append(
                {
                    "kind": "event",
                    "sort": (seg["start"], 0),
                    "start": seg["start"],
                    "end": seg["end"],
                    "time": f"{hhmm(seg['start'])}-{hhmm(seg['end'])}",
                    "title": event["name"],
                    "detail": event["kindLabel"],
                    "where": event.get("where")  # the referee count blocks name their people
                    or ", ".join(
                        tables[t]["name"] for t in event.get("locations", ()) if t in tables
                    ),
                    "scope": event["scope"],
                    "id": event["id"],
                    "item": f"event:{event['id']}",
                    "url": event["url"],
                    "selectable": False,
                    "data": event,
                }
            )
    out = []
    for day in data["days"]:
        items = sorted(rows.get(day["date"], []), key=lambda r: r["sort"])
        out.append({"day": day, "rows": items})
    return out
