"""The data behind the tournament calendar page: one plain dict, rendered twice.

The page draws the grid in the browser (``static/js/calendar_app.js``) from this dict, and the
server renders the list view from the same dict, so the two never disagree about what is on the
calendar. Nothing here writes; the moves go through ``core.views.calendar_api``.

The items come from the providers each app registers (``core.calendar_feed``): matches and runs
in ``matches`` (``kind`` tells them apart), calendar items in ``events``. This module reads the
tournament's days, leagues and locations and imports no sport app. What the caller sees is cut
to their leagues: a league, and its matches and runs, need ``Cap.SCHEDULE_VIEW`` in it. Times are
minutes after local midnight on an ISO day, in the tournament's zone.
"""

from __future__ import annotations

import datetime
from collections import defaultdict

from django.urls import reverse

from core import calendar_feed
from core.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.models import Field
from core.numbering import natural_name_key
from core.roles import Cap
from core.team_event_models import TeamEvent

#: Disciplines in the order they are listed everywhere (Rescue, OnStage, Soccer).
DISCIPLINES = [(value, label) for value, label in TeamEvent.Discipline.choices]
DEFAULT_FROM = DEFAULT_DAY_START.hour * 60
DEFAULT_TO = DEFAULT_DAY_END.hour * 60
#: Minutes added around the tables' playing times in the grid's range, so it can be dropped on.
RANGE_MARGIN = 60


def event_days(tournament) -> list[datetime.date]:
    first, last = tournament.start_date, tournament.end_date
    return [first + datetime.timedelta(days=n) for n in range((last - first).days + 1)]


class CalendarData:
    """Builds the dict for one tournament and one caller (``staff``)."""

    def __init__(self, tournament, staff):
        self.tournament = tournament
        self.staff = staff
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
                    "hue": (350 + index * 47) % 360,
                    **calendar_feed.league_grid(league, opens),
                    "editable": Cap.SCHEDULE_EDIT in self.staff.caps(league),
                }
            )
        return out

    def _hours(self):
        """The hours of every table, read once (core.hours)."""
        if getattr(self, "_hours_cache", None) is None:
            from core.hours import TournamentHours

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
        rescue_shown = any(lg.league_type == "rescue" for lg in self.visible)
        for field in self._fields:
            served = [lg.pk for lg in field.leagues.all()]
            if field.pk not in holding:
                if served and not set(served) & self.visible_ids:
                    continue
                if field.group == Field.Group.RESCUE and not rescue_shown:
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
                        if field.group == Field.Group.SOCCER and field.table_type != "other"
                        else ""
                    ),
                    "test": bool(getattr(field, "is_test", False)),
                    "leagues": served,
                    "windows": dict(windows),
                    # Painting playing times (W-11): the page may offer it for this table.
                    "paintable": paintable(field),
                    "digest": hours.digest(field),
                }
            )
        return out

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

    def stages(self):
        from core.models import Stage

        out = []
        for stage in Stage.objects.filter(league__in=self.visible).select_related("league"):
            if stage.league.league_type != "soccer" or Cap.SCHEDULE_EDIT not in self.staff.caps(
                stage.league
            ):
                continue
            out.append(
                {
                    "id": stage.pk,
                    "name": stage.name,
                    "league": stage.league_id,
                    "ripple": self._url(
                        "soccer:stage_ripple", abbrev=stage.league.abbrev, pk=stage.pk
                    ),
                }
            )
        return out

    def urls(self):
        return {
            "data": self._url("tournament:calendar_data"),
            "marks": self._url("tournament:calendar_marks"),
            "move": self._url("tournament:calendar_move"),
            "swap": self._url("tournament:calendar_swap"),
            "shift": self._url("tournament:calendar_shift"),
            "unplace": self._url("tournament:calendar_unplace"),
            "publish": self._url("tournament:calendar_publish"),
            "publishPreview": self._url("tournament:calendar_publish_preview"),
            "eventMove": self._url("tournament:calendar_event_move"),
            "eventNew": self._url("tournament:team_event_create"),
            "eventEditTemplate": self._url("tournament:team_event_edit", pk=0).replace(
                "/0/", "/{id}/"
            ),
            "paint": self._url("tournament:calendar_paint"),
            "publishDrafts": self._url("tournament:team_event_publish"),
            "reminders": self._url("tournament:calendar_reminders"),
            "moveColumn": self._url("tournament:calendar_move_column"),
        }

    def feed(self) -> dict[str, list[dict]]:
        """``{provider key: items}`` from every registered provider (``core.calendar_feed``)."""
        ctx = calendar_feed.FeedContext(
            tournament=self.tournament,
            staff=self.staff,
            visible_leagues=self.visible,
            all_leagues=self.all_leagues,
            locations=self._fields_raw,
            days=self.days,
        )
        return {provider.key: provider.items(ctx) for provider in calendar_feed.providers()}

    def build(self) -> dict:
        self._load_fields()
        leagues = self.leagues()
        feed = self.feed()
        events = feed.pop("event", [])
        tables = self.tables(
            holding={pk for e in events for pk in [*e["held"], e["table"]] if pk is not None}
        )
        # Matches and runs share the grid; one without a day waits in the tray.
        items = [item for key in sorted(feed) for item in feed[key]]
        placed = [item for item in items if item["day"] is not None]
        unplaced = [item for item in items if item["day"] is None]
        first, last = self.window(placed, events, tables)
        can_add = Cap.TOURNAMENT_SETTINGS in self.staff.caps() or any(
            lg["editable"] for lg in leagues
        )
        present = {lg["discipline"] for lg in leagues}
        return {
            "tz": self.tournament.timezone,
            "archived": self.tournament.is_archived,
            "days": [
                {
                    "date": d.isoformat(),
                    "short": f"{d:%a} {d.day} {d:%b}",
                    "full": f"{d:%A} {d.day} {d:%B}",
                }
                for d in self.days
            ],
            "from": first,
            "to": last,
            "disciplines": [
                {"key": value, "label": label} for value, label in DISCIPLINES if value in present
            ],
            "leagues": leagues,
            "teams": self.teams(),
            "tables": tables,
            "matches": placed,
            "unplaced": unplaced,
            "events": events,
            "stages": self.stages(),
            "canAdd": can_add and not self.tournament.is_archived,
            "canPaint": any(t["paintable"] for t in tables),
            "urls": self.urls(),
        }


def build_calendar_data(tournament, staff) -> dict:
    return CalendarData(tournament, staff).build()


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
                "where": table["name"] if table else "No field",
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
