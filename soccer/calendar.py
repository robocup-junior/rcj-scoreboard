"""Soccer on the event calendar: tables as lanes, matches as cards, leagues as week bands (#370).

A provider for ``core.calendar``. It reads the schedule; it never changes it. A match
shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league, so a committee sees only
its own leagues. Matches without a time are not on the grid; they are counted in a note
that links to the stage's schedule page.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from urllib.parse import urlencode

from django.urls import reverse

from core.calendar import CalendarContext, CalItem, Lane, register
from core.numbering import natural_name_key
from core.roles import Cap
from soccer import schedule_problems
from soccer.models import Match
from soccer.scheduling import effective_match_duration

NO_TABLE = "field:none"

_PROBLEM_TEXT = {
    schedule_problems.FIELD_OVERLAP: "Overlaps another match on this table",
    schedule_problems.TEAM_OVERLAP: "A team plays two matches at once",
    schedule_problems.TEAM_REST: "A team has less rest than the league allows",
    schedule_problems.REFEREE_OVERLAP: "A referee is on two matches at once",
    schedule_problems.BLOCKED_PERIOD: "During a blocked period",
    schedule_problems.BEFORE_FEEDERS: "Starts before the match that feeds it ends",
}


def table_badge(field) -> str:
    return "" if field.table_type == "other" else field.get_table_type_display()


def side_label(match, side: str) -> str:
    """A team's name, else what the slot waits for ("Winner SF1", "Round 3 pairing")."""
    team = match.home_team if side == "home" else match.away_team
    if team is not None:
        return team.name
    return getattr(match, f"{side}_placeholder") or "To be decided"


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
            return self._bands(ctx, matches)
        items = self._windows(ctx) + self._cards(ctx, matches)
        return items

    # --- items --------------------------------------------------------------------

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
