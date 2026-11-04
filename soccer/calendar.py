"""Soccer on the event calendar: tables as lanes, matches as cards, leagues as week bands (#370).

A provider for ``core.calendar``. It reads the schedule; it never changes it. A match
shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league, so a committee sees only
its own leagues. Matches without a time are not on the grid; they are counted in a note
that links to the stage's schedule page.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlencode

from django.db.models import prefetch_related_objects
from django.urls import reverse

from core.calendar import CalendarContext, CalItem, Lane, register
from core.numbering import natural_name_key
from core.roles import Cap
from soccer import schedule_problems
from soccer import warnings as registry
from soccer.models import Match
from soccer.published import only_what_the_caller_may_see
from soccer.schedule_changes import (
    TEST_TABLE_WARNING,
    blocked_overlaps,
    placement_conflicts,
    rest_shortfalls,
)
from soccer.scheduling import (
    RUNNERUP_PREFIX,
    WINNER_PREFIX,
    PlannedPlacement,
    _build_preload,
    _day_blocks,
    _grid_for,
    effective_match_duration,
)

NO_TABLE = "field:none"

# Every problem kind reads its name from the warning registry.
_PROBLEM_TEXT = {key: kind.name for key, kind in registry.REGISTRY.items()}


def table_badge(field) -> str:
    parts = [] if field.table_type == "other" else [field.get_table_type_display()]
    if field.is_test:
        parts.append("Test table")
    return " \u00b7 ".join(parts)


def side_label(match, side: str) -> str:
    """A team's name, else what the slot waits for ("Winner SF1", "Round 3 pairing")."""
    team = match.home_team if side == "home" else match.away_team
    if team is not None:
        return team.name
    return getattr(match, f"{side}_placeholder") or "To be decided"


@dataclass(frozen=True)
class Candidate:
    """One slot offered for the picked match: a table and a start on the league's grid."""

    day: datetime.date
    field: object
    start: datetime.datetime
    end: datetime.datetime
    state: str  # free | warn | conflict
    reasons: tuple[str, ...] = ()


def _feeder_warning(match, tournament) -> tuple[list[str], list[Match]]:
    codes = [
        placeholder.removeprefix(prefix)
        for placeholder in (match.home_placeholder, match.away_placeholder)
        for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX)
        if placeholder.startswith(prefix)
    ]
    if not codes:
        return [], []
    feeders = list(
        Match.objects.filter(
            stage__league__tournament=tournament, code__in=codes, scheduled_start__isnull=False
        ).select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
    )
    return codes, feeders


def candidate_slots(match, ctx) -> list[Candidate]:
    """Every grid slot of the match's league on the days shown, each judged by the same
    checks the match form runs: ``placement_conflicts`` (hard) and the blocked-period and
    team-rest warnings (soft), plus "before its feeders" for a knockout match."""
    league = match.stage.league
    state = _build_preload(match.stage, exclude_match_ids=[match.pk])
    prefetch_related_objects([pitch for pitch, _ in state.eligible_fields], "leagues")
    duration = effective_match_duration(match)
    assignments = [(row.referee, row.role) for row in match.match_referees.all()]
    _codes, feeders = _feeder_warning(match, ctx.tournament)
    feeder_end = max(
        (f.scheduled_start + effective_match_duration(f) for f in feeders), default=None
    )
    found = []
    for day in ctx.dates:
        blocks = _day_blocks(league, day, state)
        for pitch, windows in state.eligible_fields:
            for opens, closes in windows:
                if opens.date() != day or closes - opens < duration:
                    continue
                grid = _grid_for(league, opens, state, blocks)
                if grid is None:
                    continue
                last = closes - duration + datetime.timedelta(microseconds=1)
                for start in grid.points(opens, last):
                    placement = PlannedPlacement(match, start, pitch, assignments)
                    hard = placement_conflicts(placement, state)
                    reasons = []
                    if not hard:
                        reasons += [
                            f"{registry.name(registry.BLOCKED_PERIOD)}: {b.name}"
                            for b in blocked_overlaps(placement, state)
                        ]
                        if rest_shortfalls(placement, state):
                            reasons.append(registry.name(registry.TEAM_REST))
                        if pitch.is_test:
                            reasons.append(TEST_TABLE_WARNING)
                        if feeder_end is not None and start < feeder_end:
                            reasons.append(registry.name(registry.BEFORE_FEEDERS))
                    found.append(
                        Candidate(
                            day,
                            pitch,
                            start,
                            start + duration,
                            "conflict" if hard else "warn" if reasons else "free",
                            tuple(hard or reasons),
                        )
                    )
    return found


def place_url(ctx, match, candidate) -> str:
    """The match's own schedule form, pre-filled with the slot; it comes back to the calendar."""
    local = candidate.start.astimezone(ctx.tz)
    query = urlencode(
        {
            "start": local.strftime("%Y-%m-%dT%H:%M"),
            "field": candidate.field.pk,
            "next": ctx.after_place,
        }
    )
    return (
        reverse("soccer:match_schedule", kwargs={"slug": ctx.tournament.slug, "code": match.code})
        + "?"
        + query
    )


class SoccerCalendar:
    key = "soccer"

    # --- shared, per request ------------------------------------------------------

    def _matches(self, ctx: CalendarContext):
        if "soccer_matches" in ctx.cache:
            return ctx.cache["soccer_matches"]
        leagues = ctx.leagues_of("soccer")
        rows = []
        if leagues:
            qs = (
                Match.objects.filter(
                    stage__league__in=leagues, is_bye=False, scheduled_start__isnull=False
                )
                .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
                .select_related(
                    "stage__league__tournament__schedule_template",
                    "stage__league__schedule_overrides",
                    "home_team",
                    "away_team",
                    "field",
                )
                .prefetch_related("match_referees__referee")
                .order_by("scheduled_start", "pk")
            )
            # Internal matches only for those who can edit that league's schedule (Q6).
            qs = only_what_the_caller_may_see(qs, ctx.staff, leagues)
            if ctx.stage is not None:
                qs = qs.filter(stage=ctx.stage)
            first, _ = ctx.day_bounds(min(ctx.dates))
            _, last = ctx.day_bounds(max(ctx.dates))
            rows = list(
                qs.filter(
                    scheduled_start__gte=first - datetime.timedelta(days=1),
                    scheduled_start__lt=last,
                )
            )
        ctx.cache["soccer_matches"] = rows
        return rows

    def _fields(self, ctx: CalendarContext):
        if "soccer_fields" in ctx.cache:
            return ctx.cache["soccer_fields"]
        leagues = {league.pk for league in ctx.leagues_of("soccer")}
        fields = []
        if leagues:
            candidates = ctx.tournament.fields.prefetch_related("leagues", "availability")
            fields = sorted(
                (
                    field
                    for field in candidates
                    if not field.leagues.all()
                    or leagues & {league.pk for league in field.leagues.all()}
                ),
                key=natural_name_key,
            )
        ctx.cache["soccer_fields"] = fields
        return fields

    def _problems(self, ctx: CalendarContext) -> dict[int, list[str]]:
        if "soccer_problems" not in ctx.cache:
            found = defaultdict(list)
            for problem in schedule_problems.detect(ctx.tournament):
                text = _PROBLEM_TEXT.get(problem.kind, problem.kind)
                if problem.kind == schedule_problems.BLOCKED_PERIOD:
                    text = f"{text}: {problem.detail}"
                if text not in found[problem.match.pk]:
                    found[problem.match.pk].append(text)
            ctx.cache["soccer_problems"] = found
        return ctx.cache["soccer_problems"]

    # --- the provider interface ---------------------------------------------------

    def lanes(self, ctx: CalendarContext) -> list[Lane]:
        leagues = ctx.leagues_of("soccer")
        if ctx.view == "week":
            return [Lane(f"league:{league.pk}", league.abbrev, "Soccer") for league in leagues]
        lanes = [
            Lane(
                f"field:{field.pk}",
                field.name,
                "Soccer",
                table_badge(field),
                always=True,
                windowed=True,
            )
            for field in self._fields(ctx)
        ]
        if ctx.paint is not None and all(lane.key != f"field:{ctx.paint.pk}" for lane in lanes):
            lanes.append(
                Lane(f"field:{ctx.paint.pk}", ctx.paint.name, "Soccer", always=True, windowed=True)
            )
        if any(match.field_id is None for match in self._matches(ctx)):
            lanes.append(Lane(NO_TABLE, "No table", "Soccer"))
        return lanes

    def items(self, ctx: CalendarContext) -> list[CalItem]:
        leagues = ctx.leagues_of("soccer")
        if not leagues:
            return []
        matches = self._matches(ctx)
        self._note_unplaced(ctx)
        if ctx.view == "week":
            self.candidates(ctx)  # listed under the grid, not drawn in it
            return self._bands(ctx, matches)
        return self._windows(ctx) + self._cards(ctx, matches) + self._slots(ctx) + self._cells(ctx)

    # --- items --------------------------------------------------------------------

    def candidates(self, ctx) -> list[Candidate]:
        if "soccer_candidates" not in ctx.cache:
            ctx.cache["soccer_candidates"] = (
                candidate_slots(ctx.pick, ctx)
                if ctx.pick is not None and ctx.pick.stage.league.league_type == "soccer"
                else []
            )
        return ctx.cache["soccer_candidates"]

    def _cells(self, ctx) -> list[CalItem]:
        """Painting: a 15-minute cell per quarter hour of the day on the painted table."""
        table = ctx.paint
        if table is None or ctx.view != "day":
            return []
        day = ctx.dates[0]
        windows = [w for w in table.availability.all() if w.date == day]
        first = min([datetime.time(7), *[w.starts_at.replace(minute=0) for w in windows]])
        last = max([datetime.time(22), *[w.ends_at for w in windows]])
        step = datetime.timedelta(minutes=15)
        moment = ctx.at(day, first)
        stop = ctx.at(day, last) if last > first else ctx.at(day, datetime.time(23, 45))
        cells = []
        while moment < stop:
            local = moment.astimezone(ctx.tz).time().replace(tzinfo=None)
            on = any(w.starts_at <= local < w.ends_at for w in windows)
            cells.append(
                CalItem(
                    kind="cell",
                    lane=f"field:{table.pk}",
                    start=moment,
                    end=moment + step,
                    label=f"{local:%H:%M}",
                    state="on" if on else "off",
                    source=self.key,
                    obj_id=len(cells),
                )
            )
            moment += step
        return cells

    def _slots(self, ctx) -> list[CalItem]:
        """Slot buttons for the picked match in the table columns (day view)."""
        items = []
        for slot in self.candidates(ctx):
            if slot.state == "conflict":
                continue  # the cards already show what is in the way
            items.append(
                CalItem(
                    kind="candidate",
                    lane=f"field:{slot.field.pk}",
                    start=slot.start,
                    end=slot.end,
                    label=f"{ctx.local(slot.start):%H:%M}",
                    detail="Free" if slot.state == "free" else "Warning",
                    url=place_url(ctx, ctx.pick, slot),
                    state=slot.state,
                    reasons=slot.reasons,
                    source=self.key,
                )
            )
        return items

    def _windows(self, ctx) -> list[CalItem]:
        """The playing times of each table; outside them the lane reads as closed."""
        dates = set(ctx.dates)
        items = []
        for field in self._fields(ctx):
            for window in field.availability.all():
                if window.date in dates:
                    items.append(
                        CalItem(
                            kind="window",
                            lane=f"field:{field.pk}",
                            start=ctx.at(window.date, window.starts_at),
                            end=ctx.at(window.date, window.ends_at),
                            label="",
                            source=self.key,
                            obj_id=window.pk,
                        )
                    )
        return items

    def _cards(self, ctx, matches) -> list[CalItem]:
        problems = self._problems(ctx)
        edit = {
            league.pk: Cap.SCHEDULE_EDIT in ctx.staff.caps(league)
            for league in ctx.leagues_of("soccer")
        }
        items = []
        for match in matches:
            start = match.scheduled_start
            end = start + effective_match_duration(match)
            pending = match.is_pairing_pending
            done = match.status in Match.TERMINAL_STATUSES
            refs = ", ".join(str(row.referee) for row in match.match_referees.all())
            teams = f"{side_label(match, 'home')} v {side_label(match, 'away')}"
            reasons = tuple(problems.get(match.pk, ()))
            items.append(
                CalItem(
                    kind="pending" if pending else "match",
                    lane=f"field:{match.field_id}" if match.field_id else NO_TABLE,
                    start=start,
                    end=end,
                    label=match.code,
                    detail=teams + (f" · {refs}" if refs else ""),
                    url=(
                        reverse(
                            "soccer:match_schedule",
                            kwargs={"slug": ctx.tournament.slug, "code": match.code},
                        )
                        if edit.get(match.stage.league_id)
                        else None
                    ),
                    state="flagged" if reasons else "done" if done else "scheduled",
                    reasons=reasons,
                    source=self.key,
                    obj_id=match.pk,
                )
            )
        return items

    def _bands(self, ctx, matches) -> list[CalItem]:
        """One compact band per league and day: "SIR · 6 matches", with its time span."""
        problems = self._problems(ctx)
        groups = defaultdict(list)
        for match in matches:
            groups[(match.stage.league_id, ctx.local(match.scheduled_start).date())].append(match)
        league_by_id = {league.pk: league for league in ctx.leagues_of("soccer")}
        items = []
        for (league_id, day), rows in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if day not in ctx.dates:
                continue
            league = league_by_id[league_id]
            start = min(m.scheduled_start for m in rows)
            end = max(m.scheduled_start + effective_match_duration(m) for m in rows)
            pending = sum(m.is_pairing_pending for m in rows)
            flagged = sum(1 for m in rows if m.pk in problems)
            detail = f"{pending} to be paired" if pending else ""
            reasons = (f"{flagged} with a clash or warning",) if flagged else ()
            query = urlencode({"view": "day", "date": day.isoformat(), "league": league_id})
            items.append(
                CalItem(
                    kind="band",
                    lane=f"league:{league_id}",
                    start=start,
                    end=end,
                    label=f"{league.abbrev} · {len(rows)} match{'es' if len(rows) != 1 else ''}",
                    detail=detail,
                    url=reverse("tournament:calendar", kwargs={"slug": ctx.tournament.slug})
                    + f"?{query}",
                    state="flagged" if flagged else "scheduled",
                    reasons=reasons,
                    source=self.key,
                    obj_id=league_id,
                )
            )
        return items

    def _note_unplaced(self, ctx) -> None:
        if ctx.cache.get("soccer_noted"):
            return
        ctx.cache["soccer_noted"] = True
        qs = Match.objects.filter(
            stage__league__in=ctx.leagues_of("soccer"),
            is_bye=False,
            scheduled_start__isnull=True,
            status=Match.Status.SCHEDULED,
        )
        qs = only_what_the_caller_may_see(qs, ctx.staff, ctx.leagues_of("soccer"))
        if ctx.stage is not None:
            qs = qs.filter(stage=ctx.stage)
        count = qs.count()
        if count:
            ctx.notes.append(
                (
                    f"{count} soccer match{'es have' if count != 1 else ' has'} no time yet, "
                    "so not on the calendar.",
                    None,
                )
            )


register(SoccerCalendar())
