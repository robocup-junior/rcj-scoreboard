"""The data behind the tournament calendar page: one plain dict, rendered twice.

The page draws the grid in the browser (``static/js/calendar_app.js``) from this dict, and the
server renders the list view from the same dict, so the two never disagree about what is on the
calendar. Nothing here writes; the moves go through ``core.views.calendar_api``.

What the caller sees is cut to their leagues: a match, a run or a league needs
``Cap.SCHEDULE_VIEW`` in its league, an event shows when it is for the whole competition or for
a league the caller may see (the rule the old event provider used). Staff text never goes in; an
item's ``people`` (who runs it, who is missing; ``core.people``) only for a caller with
``Cap.SCHEDULE_VIEW``. Times are minutes after local midnight on an ISO day, in the tournament's
zone.

``is_test`` on a table arrives with the setup steps (step 5); until then no table is a test
table (``getattr`` keeps this working before and after).
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections import defaultdict

from django.urls import reverse

from core import people
from core.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.event_categories import categories_of
from core.models import Field
from core.numbering import natural_name_key
from core.roles import Cap
from core.team_event_models import TeamEvent
from core.team_events import (
    audiences,
    calendar_events,
    can_edit_event,
    can_see_drafts,
    conflict_count,
    editable_leagues,
    event_can_publish,
    event_league_ids,
    published_view,
    scope_league_ids,
)

#: Disciplines in the order they are listed everywhere (Rescue, OnStage, Soccer).
DISCIPLINES = [(value, label) for value, label in TeamEvent.Discipline.choices]
WIDE = ("competition", "discipline", "league")
DEFAULT_FROM = DEFAULT_DAY_START.hour * 60
DEFAULT_TO = DEFAULT_DAY_END.hour * 60
#: Minutes added around the tables' playing times in the grid's range, so it can be dropped on.
RANGE_MARGIN = 60


def _minutes(moment: datetime.datetime) -> int:
    return moment.hour * 60 + moment.minute


def scope_of(event) -> dict:
    """The event's scope as ids: ``kind`` is competition, discipline, league, team (one team),
    group (several teams) or mixed."""
    disciplines = event.discipline_list
    leagues = [lg.pk for lg in event.leagues.all()]
    teams = [t.pk for t in event.teams.all()]
    parts = bool(disciplines) + bool(leagues) + bool(teams)
    if parts == 0:
        kind = "competition"
    elif parts > 1:
        kind = "mixed"
    elif disciplines:
        kind = "discipline"
    elif leagues:
        kind = "league"
    else:
        kind = "team" if len(teams) == 1 else "group"
    return {"kind": kind, "disciplines": disciplines, "leagues": leagues, "teams": teams}


def group_label(match) -> tuple[str, str]:
    """``(key, label)`` of the round a match belongs to: a Swiss round, else its whole stage
    (a knockout, a round robin)."""
    stage = match.stage
    abbrev = stage.league.abbrev
    if match.stage_round_id is not None:
        return (
            f"s{stage.pk}-r{match.stage_round_id}",
            f"{abbrev} {stage.name} R{match.stage_round.index}",
        )
    return f"s{stage.pk}", f"{abbrev} {stage.name}"


def _side(match, side: str) -> str:
    team = match.home_team if side == "home" else match.away_team
    if team is not None:
        return team.name
    return getattr(match, f"{side}_placeholder") or "To be decided"


def event_days(tournament) -> list[datetime.date]:
    first, last = tournament.start_date, tournament.end_date
    return [first + datetime.timedelta(days=n) for n in range((last - first).days + 1)]


class CalendarData:
    """Builds the dict for one tournament and one caller (``staff``)."""

    def __init__(self, tournament, staff):
        self.tournament = tournament
        self.staff = staff
        self.tz = zoneinfo.ZoneInfo(tournament.timezone)
        self.days = event_days(tournament)
        self.slug = tournament.slug
        # Who runs an item is staff information: names only for those who see the schedule.
        self.people_ok = Cap.SCHEDULE_VIEW in staff.caps()

    # --- helpers ------------------------------------------------------------------------

    def local(self, moment):
        return moment.astimezone(self.tz)

    def _url(self, name, **kwargs):
        return reverse(name, kwargs={"slug": self.slug, **kwargs})

    def _people(self, needs, assigned) -> list[dict]:
        """The item's people (``core.people.staffing``): nothing for a caller who does not see
        the schedule, so no name and no count of missing people reaches them."""
        return people.staffing(needs, assigned) if self.people_ok else []

    def _seated(self, events) -> dict[int, list]:
        """``{event id: [(role, Person)]}`` from the prefetched seat rows (the live rows, also
        for a published view: who runs it is staff information, never in the snapshot)."""
        rows = {e.pk: list(e.teameventuser_set.all()) for e in events}
        names = people.user_names(self.tournament, {r.user_id for rs in rows.values() for r in rs})
        out = {}
        for event in events:
            out[event.pk] = [
                (r.role, people.Person(f"user:{r.user_id}", names.get(r.user_id, "")))
                for r in rows[event.pk]
            ] + [
                (
                    r.role,
                    people.Person(
                        f"referee:{r.referee_id}",
                        f"{r.referee.first_name} {r.referee.last_name}".strip(),
                    ),
                )
                for r in event.teameventreferee_set.all()
            ]
        return out

    def _referees_needed(self):
        """``stage -> referees each match needs``, as ``soccer.assignments.required_referees``
        counts them, read once: the stage's own setting, else the tournament's (1 without
        one)."""
        from soccer.models import ScheduleTemplate, SoccerStageConfig

        own = dict(
            SoccerStageConfig.objects.filter(
                stage__league__in=self.visible, referees_per_match__isnull=False
            ).values_list("stage_id", "referees_per_match")
        )
        try:
            default = self.tournament.schedule_template.referees_per_match
        except ScheduleTemplate.DoesNotExist:
            default = 1
        return lambda stage: own.get(stage.pk, default)

    def segments(self, start, end) -> list[dict]:
        """The pieces of ``start``-``end`` on each shown day."""
        out = []
        for day in self.days:
            day_start = datetime.datetime.combine(day, datetime.time(), tzinfo=self.tz)
            day_end = day_start + datetime.timedelta(days=1)
            if end <= day_start or start >= day_end:
                continue
            a, b = max(start, day_start), min(end, day_end)
            end_minutes = 1440 if b >= day_end else _minutes(self.local(b))
            out.append(
                {"day": day.isoformat(), "start": _minutes(self.local(a)), "end": end_minutes}
            )
        return out

    # --- the parts ----------------------------------------------------------------------

    def leagues(self):
        from soccer.scheduling import league_grid_anchor, league_slot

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
                f
                for f in self._fields_raw
                if f["group"] == Field.group_for(league)
                and (not f["leagues"] or league.pk in f["leagues"])
            ]
            anchors = {}
            for day in self.days:
                opens = [
                    start
                    for f in usable
                    if not by_id[f["id"]].is_test
                    for start, _end in hours.placement(by_id[f["id"]], league, day)
                ]
                anchor = league_grid_anchor(league, opens)
                if anchor is not None:
                    anchors[day.isoformat()] = anchor.hour * 60 + anchor.minute
            out.append(
                {
                    "id": league.pk,
                    "abbrev": league.abbrev,
                    "name": league.name,
                    "discipline": league.league_type,
                    "hue": (350 + index * 47) % 360,
                    "slot": max(1, int(league_slot(league).total_seconds() // 60)),
                    "anchors": anchors,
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

    def matches(self):
        from soccer.models import Match
        from soccer.published import only_what_the_caller_may_see
        from soccer.scheduling import effective_match_duration

        rows = (
            Match.objects.filter(stage__league__in=self.visible, is_bye=False)
            .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
                "stage_round",
                "home_team",
                "away_team",
            )
            .prefetch_related("match_referees__referee")
            .order_by("scheduled_start", "pk")
        )
        # Internal matches only for those who can edit that league's schedule (Q6).
        rows = only_what_the_caller_may_see(rows, self.staff, self.visible)
        placed, unplaced = [], []
        edit = {lg.pk: Cap.SCHEDULE_EDIT in self.staff.caps(lg) for lg in self.visible}
        locked = self.tournament.is_archived
        referees_needed = self._referees_needed()
        for match in rows:
            league = match.stage.league
            group_key, group = group_label(match)
            item = {
                "id": match.pk,
                "kind": "match",
                "code": match.code,
                "league": league.pk,
                "stage": match.stage_id,
                "stageName": match.stage.name,
                "group": group,
                "groupKey": group_key,
                "home": _side(match, "home"),
                "away": _side(match, "away"),
                "homeTeam": match.home_team_id,
                "awayTeam": match.away_team_id,
                "pending": match.is_pairing_pending,
                # internal / published / changed: the publish state (soccer.published).
                "pub": match.publish_state,
                "version": match.version,
                "token": match.version,
                "done": match.status in Match.TERMINAL_STATUSES,
                "edit": edit[league.pk] and not locked and match.is_reschedulable,
                "url": self._url("soccer:match_schedule", number=match.number)
                if edit[league.pk] and match.code
                else None,
                "dur": int(effective_match_duration(match).total_seconds() // 60),
                "people": self._people(
                    people.match_needs(referees_needed(match.stage)),
                    [
                        (
                            people.REFEREE,
                            people.Person(
                                f"referee:{row.referee_id}",
                                f"{row.referee.first_name} {row.referee.last_name}".strip(),
                            ),
                        )
                        for row in match.match_referees.all()
                    ],
                ),
            }
            if match.scheduled_start is None or (
                match.field_id is None and match.status == Match.Status.SCHEDULED
            ):
                # A start with no table is not on the grid either: it waits in the tray.
                if match.status == Match.Status.SCHEDULED:
                    unplaced.append({**item, "day": None, "start": None, "table": None})
                continue
            start = self.local(match.scheduled_start)
            placed.append(
                {
                    **item,
                    "day": start.date().isoformat(),
                    "start": _minutes(start),
                    "table": match.field_id,
                }
            )
        return placed, unplaced

    def runs(self):
        from rescue.calendar import run_length
        from rescue.models import RescueRun

        leagues = [lg for lg in self.visible if lg.league_type == "rescue"]
        if not leagues:
            return []
        runs = list(
            RescueRun.objects.filter(stage__league__in=leagues, start_time__isnull=False)
            .exclude(status=RescueRun.Status.CANCELLED)
            .select_related("stage__league", "team", "field", "map")
            .order_by("start_time", "pk")
        )
        seated = people.run_people(self.tournament, [r.pk for r in runs]) if self.people_ok else {}
        out = []
        for run in runs:
            start = self.local(run.start_time)
            out.append(
                {
                    "id": run.pk,
                    "kind": "run",
                    "code": f"Run {run.pk}",
                    "league": run.stage.league_id,
                    "stage": run.stage_id,
                    "stageName": run.stage.name,
                    "group": f"{run.stage.league.abbrev} {run.stage.name}",
                    "groupKey": f"run-s{run.stage_id}",
                    "home": run.team.name if run.team_id else "No team",
                    "away": "",
                    "homeTeam": run.team_id,
                    "awayTeam": None,
                    "pending": False,
                    "version": 0,
                    "token": None,
                    "done": run.status in (run.Status.SCORED, run.Status.SIGNED),
                    "edit": False,  # runs are shown, never moved (D-RES-03-1)
                    "url": self._url(
                        "rescue:stage_runs", abbrev=run.stage.league.abbrev, pk=run.stage_id
                    ),
                    "dur": int(run_length(run).total_seconds() // 60),
                    "people": self._people(people.RUN_NEEDS, seated.get(run.pk, [])),
                    "day": start.date().isoformat(),
                    "start": _minutes(start),
                    "table": run.field_id,
                }
            )
        return out

    def events(self):
        mine = editable_leagues(self.staff, self.tournament)
        mine_ids = {league.pk for league in mine}
        host = Cap.TOURNAMENT_SETTINGS in self.staff.caps()
        rows = list(
            calendar_events(self.tournament).prefetch_related(
                "staff_referees",
                "staff_users",
                "teameventuser_set",
                "teameventreferee_set__referee",
            )
        )
        if not can_see_drafts(self.staff, editable=mine):
            # Viewers see published events only: no name, place, time or count of a draft.
            rows = published_view([event for event in rows if not event.is_draft])
        team_league = {}
        for event in rows:
            for team in event.teams.all():
                team_league[team.pk] = team.league_id
        members = audiences([e for e in rows if not e.is_venue])
        # A cancelled item stays on the calendar but blocks nothing and clashes with nothing.
        conflicts = conflict_count(
            self.tournament, [e for e in rows if e.status != TeamEvent.Status.CANCELLED]
        )
        locked = self.tournament.is_archived
        seated = self._seated(rows) if self.people_ok else {}
        shown = [
            f for f in self._fields_raw if not f["leagues"] or set(f["leagues"]) & self.visible_ids
        ]
        out = []
        cats = {c.key: c for c in categories_of(self.tournament)}
        for event in rows:
            event._category_labels = {k: c.label for k, c in cats.items()}
            first = cats.get(event.kind)
            scope_leagues = scope_league_ids(event, self.all_leagues)  # None: everyone
            league_ids = set(scope_leagues or ()) | {team_league[t.pk] for t in event.teams.all()}
            if not event.is_competition_wide and not league_ids & self.visible_ids:
                continue
            # The band (P-C4): the tables of the leagues in the scope; a table serving no league
            # serves them all. A whole-competition event spans every table.
            band_tables = [
                f["id"]
                for f in shown
                if event.is_competition_wide or not f["leagues"] or set(f["leagues"]) & league_ids
            ]
            may_edit = can_edit_event(self.staff, event, editable=mine) and not locked
            cancelled = event.status == TeamEvent.Status.CANCELLED
            editable = (
                may_edit and not cancelled
            )  # drag, select and bulk actions: not for a cancelled item
            start, end = self.local(event.starts_at), self.local(event.ends_at)
            out.append(
                {
                    "id": event.pk,
                    "token": event.updated_at.isoformat(),
                    "name": event.name,
                    "kind": event.kind,
                    "kindLabel": event.get_kind_display(),
                    "categories": list(event.categories or [event.kind]),
                    "colour": first.colour if first else "",
                    "scheduling": event.scheduling,
                    "venue": event.is_venue,
                    "info": event.is_info or event.kind == TeamEvent.Kind.INFO,
                    "draft": event.is_draft,
                    "pub": event.publish_state,
                    "public": event.public,
                    "scope": scope_of(event),
                    "start": event.starts_at.isoformat(),
                    "end": event.ends_at.isoformat(),
                    "startLocal": start.strftime("%Y-%m-%d %H:%M"),
                    "endLocal": end.strftime("%H:%M")
                    if start.date() == end.date()
                    else end.strftime("%Y-%m-%d %H:%M"),
                    "segments": self.segments(event.starts_at, event.ends_at),
                    "held": [] if cancelled else sorted(event.field_ids),
                    "locations": sorted(event.field_ids),
                    "cancelled": cancelled,
                    "table": min(event.field_ids) if event.field_ids else None,
                    "tables": band_tables,
                    "teamCount": len(members.get(event.pk, ())),
                    "conflicts": conflicts.get(event.pk, 0),
                    "people": self._people(people.needs_of(first), seated.get(event.pk, [])),
                    "edit": editable,
                    "publishable": may_edit
                    and event_can_publish(event)
                    and (
                        host
                        or bool(
                            event_league_ids(
                                event,
                                leagues=self.all_leagues,
                                team_league_ids={team_league[t.pk] for t in event.teams.all()},
                            )
                            & mine_ids
                        )
                    ),
                    # A cancelled item still opens its edit page (that is where Reinstate is).
                    "url": self._url("tournament:team_event_edit", pk=event.pk)
                    if may_edit
                    else None,
                }
            )
        return out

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

    def build(self) -> dict:
        self._load_fields()
        leagues = self.leagues()
        events = self.events()
        tables = self.tables(
            holding={pk for e in events for pk in [*e["held"], e["table"]] if pk is not None}
        )
        placed, unplaced = self.matches()
        runs = self.runs()
        first, last = self.window(placed + runs, events, tables)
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
            "matches": placed + runs,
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
