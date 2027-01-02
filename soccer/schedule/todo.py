"""The to-dos about matches still to play: too few referees, a referee no longer within
their hours, a referee or a field in two matches at once, a calendar item in the way, and a
knockout match that starts too early or without its teams.

``soccer.todo`` calls this where a league's stage items are built. Each check reads the one list of
matches it loaded (``problems.matches_to_play``). Many of a kind are one line with a number. A line
is dismissed under one key per problem (``TodoItem.covers``), so it stays away when some of them
are solved and comes back with a new one. Once a problem is solved its dismissal lapses, with the
next timed work (``core.setup.todo.lapse_solved``).
"""

from __future__ import annotations

import datetime
import hashlib
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.urls import reverse

from core.roles import Cap
from core.setup.todo import PHASE_STAGES
from core.setup.todo_rules import FIXTURES, REFEREES, SCHEDULE, TodoKind
from soccer.fixtures.resolve import unfilled_sides
from soccer.models import Match, Referee
from soccer.referees.assignments import needs_referee, required_referees
from soccer.schedule import clearance, problems
from soccer.schedule import warnings as registry

KINDS = (
    TodoKind(
        "few_referees",
        "A match has too few referees",
        REFEREES,
        before=240,
        lowest=15,
        highest=2880,
        due="the match",
        urgent=True,
    ),
    TodoKind(
        registry.REFEREE_HOURS,
        "The hours of a referee no longer cover their match",
        REFEREES,
        due="the match",
    ),
    TodoKind(
        registry.FIELD_OVERLAP,
        "Two matches are on one field at the same time",
        SCHEDULE,
        due="the match",
    ),
    TodoKind(
        clearance.STEP,
        "A knockout match starts before the match it waits for has ended",
        SCHEDULE,
        help="As soon as the times are set.",
        always="Until somebody clears it, the match cannot be published.",
    ),
    TodoKind(
        registry.REFEREE_OVERLAP,
        "A referee is assigned to two matches at the same time",
        REFEREES,
        due="the match",
    ),
    TodoKind(
        "calendar_overlap",
        "A match overlaps a calendar item of its team or field",
        SCHEDULE,
        due="the match",
    ),
    TodoKind(
        "unfilled_match",
        "A knockout match still waits for a team",
        FIXTURES,
        urgent=True,
        since="the match before it ended",
    ),
)

#: A hint names this many matches; the rest are a number.
NAMED = 3


@dataclass
class MatchProblems:
    """What is wrong with the matches still to play, for every league of the tournament."""

    #: ``(match, referees it has, referees it needs)`` of the matches that start next.
    short_of_referees: list = field(default_factory=list)
    #: Every league of the tournament, for a link that shows only one of them.
    league_pks: list = field(default_factory=list)
    referee_overlaps: list = field(default_factory=list)
    #: ``(match, referee ids)``: their hours covered the match when they were assigned.
    outside_hours: list = field(default_factory=list)
    #: ``{referee id: name}`` of the referees in ``referee_overlaps`` and ``outside_hours``.
    referee_names: dict = field(default_factory=dict)
    field_overlaps: list = field(default_factory=list)
    item_overlaps: list = field(default_factory=list)
    #: Matches that start before the one that decides their teams has ended.
    early_starts: list = field(default_factory=list)
    #: ``(match, side, feeder)``: the feeder is over or cancelled, the side has no team.
    unfilled: list = field(default_factory=list)


def load(tournament, matches, *, now, tz, rules) -> MatchProblems:
    """``matches`` are ``problems.matches_to_play`` with their referees prefetched; ``rules`` are
    the tournament's to-do settings."""
    ahead = [m for m in matches if m.scheduled_start and problems.end_of(m) > now]
    overlaps = problems.referee_clashes(ahead)
    outside_hours = problems.outside_referee_hours(ahead, newly=True)
    referees = {pk for problem in overlaps for pk in problem.referee_ids}
    referees |= {pk for _match, pks in outside_hours for pk in pks}
    short = _short_of_referees(ahead, now, tz, rules)
    return MatchProblems(
        short_of_referees=short,
        league_pks=list(tournament.leagues.values_list("pk", flat=True)) if short else [],
        referee_overlaps=overlaps,
        outside_hours=outside_hours,
        referee_names={
            referee.pk: str(referee)
            for referee in Referee.objects.filter(pk__in=referees).select_related("person")
        }
        if referees
        else {},
        field_overlaps=problems.field_clashes(ahead),
        item_overlaps=problems.calendar_item_clashes(tournament, ahead),
        # Also after their planned times: publishing asks for the clearance until the result.
        early_starts=problems.early_starts([m for m in matches if m.scheduled_start]),
        unfilled=unfilled_sides(tournament, matches),
    )


def _short_of_referees(matches, now, tz, rules) -> list[tuple[Match, int, int]]:
    """The matches of a league's day that lack referees, from the set time before the first of
    them: before that, referees are still being planned. The whole day at once, so a tournament
    that assigns referees at the field dismisses it once a day."""
    days = defaultdict(list)
    for match in matches:
        if match.scheduled_start < now:
            continue
        assigned, required = len(match.match_referees.all()), required_referees(match.stage)
        if needs_referee(match, assigned, required):
            day = match.scheduled_start.astimezone(tz).date()
            days[match.stage.league, day].append((match, assigned, required))
    return [
        row
        for (league, _day), rows in days.items()
        if min(m.scheduled_start for m, _, _ in rows) <= now + rules.before("few_referees", league)
        for row in rows
    ]


def items(league, ctx, found: MatchProblems) -> list:
    return [
        *_referee_items(league, ctx, found.short_of_referees, found.league_pks),
        *_overlap_items(league, ctx, found),
        *_hours_items(league, ctx, found),
        *_field_items(league, ctx, found.field_overlaps),
        *_calendar_items(league, ctx, found.item_overlaps),
        *_early_items(league, ctx, found.early_starts),
        *_unfilled_items(league, ctx, found.unfilled),
    ]


# --- One line for one match or for many --------------------------------------------------


def _by(rows, league, key: Callable) -> dict:
    """The rows of the league's matches (``row[0]``) under ``key(match)``."""
    groups = defaultdict(list)
    for row in rows:
        if row[0].stage.league_id == league.pk:
            groups[key(row[0])].append(row)
    return groups


def _named(texts) -> str:
    """ "SIR-1, SIR-2, SIR-3 and 4 more"."""
    texts = list(dict.fromkeys(texts))
    more = len(texts) - NAMED
    if more > 0:
        return f"{', '.join(texts[:NAMED])} and {more} more"
    return " and ".join([", ".join(texts[:-1]), texts[-1]] if len(texts) > 2 else texts)


def _digest(*parts) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12]


def _url(ctx, name, league=None, stage=None, match=None) -> str:
    kwargs = {"slug": ctx.tournament.slug}
    if league is not None:
        kwargs["abbrev"] = league.abbrev
    if stage is not None:
        kwargs["pk"] = stage.pk
    if match is not None:
        kwargs["number"] = match.number
    return reverse(name, kwargs=kwargs)


def _problems_url(ctx, stage) -> str:
    """The stage's list of schedule problems, each with a link to its match."""
    return _url(ctx, "soccer:stage_rest_clashes", stage.league, stage) + "#schedule-problems"


def _item(ctx, league, *, step, group, covers, stage=None, **kwargs):
    return ctx.item(
        key=f"league:{league.pk}:{step}:{group}",
        covers=tuple(sorted(f"league:{league.pk}:{step}:{key}" for key in covers)),
        league=league,
        stage=stage,
        phase=PHASE_STAGES,
        step=step,
        required=True,
        done=False,
        **kwargs,
    )


def _at(moment: datetime.datetime, tz) -> str:
    return f"{moment.astimezone(tz):%H:%M %Z}"


def _on(moment: datetime.datetime, tz) -> str:
    local = moment.astimezone(tz)
    return f"{local:%a} {local.day} {local:%b %H:%M %Z}"


# --- The kinds ---------------------------------------------------------------------------


def _referee_items(league, ctx, rows, league_pks) -> list:
    """One line for each day."""
    out = []
    today = ctx.now.astimezone(ctx.tz).date()
    others = ",".join(f"l:{pk}" for pk in league_pks if pk != league.pk)
    by_day = _by(rows, league, lambda m: m.scheduled_start.astimezone(ctx.tz).date())
    for day, group in by_day.items():
        first, assigned, required = group[0]
        starts = _at(first.scheduled_start, ctx.tz)
        days = (day - today).days
        when = ("today", "tomorrow")[days] if days < 2 else f"on {day:%A}"
        if len(group) == 1:
            has = f"{assigned} of {required} referees" if assigned else "no referee"
            title = f"{first.code} has {has}"
            hint = f"It starts {when} at {starts}. "
            url = _url(ctx, "soccer:match_edit", match=first)
        else:
            title = f"{len(group)} matches {when} have too few referees"
            hint = f"{_named(m.code for m, _, _ in group)}. The first starts at {starts}. "
            url = (
                _url(ctx, "tournament:calendar")
                + "?"
                + urlencode({"by": "people", "hide": others} if others else {"by": "people"})
            )
        out.append(
            _item(
                ctx,
                league,
                step="few_referees",
                group=day.isoformat(),
                # One key for each empty seat: the line stays dismissed when a referee is added,
                # and comes back when one more drops out, or that one again.
                covers=[
                    f"{match.pk}:{seat}"
                    for match, has, needs in group
                    for seat in range(1, needs - has + 1)
                ],
                title=title,
                hint=hint + "Assign referees, or dismiss this if that happens at the field.",
                url=url,
                cap=Cap.REFEREES_MANAGE,
                due=first.scheduled_start,
            )
        )
    return out


def _overlap_items(league, ctx, found) -> list:
    out = []
    rows = [(p.match, p) for p in found.referee_overlaps]
    for stage, group in _by(rows, league, lambda m: m.stage).items():
        first = group[0][1]
        names = _named(sorted(found.referee_names[pk] for _, p in group for pk in p.referee_ids))
        if len(group) == 1:
            title = (
                f"{names} {'is' if len(first.referee_ids) == 1 else 'are'} assigned to "
                f"{first.other.code} and {first.match.code} at the same time"
            )
            hint = (
                f"{first.other.code} starts {_on(first.other.scheduled_start, ctx.tz)}, "
                f"{first.match.code} {_on(first.match.scheduled_start, ctx.tz)}. "
                "Assign somebody else to one of them, or move a match."
            )
            url = _url(ctx, "soccer:match_edit", match=first.match)
        else:
            matches = {m.pk for _, p in group for m in (p.other, p.match)}
            title = f"{len(matches)} overlapping matches share a referee ({stage.name})"
            hint = f"{names}. Assign somebody else to one of the matches, or move it."
            url = _problems_url(ctx, stage)
        out.append(
            _item(
                ctx,
                league,
                step=registry.REFEREE_OVERLAP,
                group=stage.pk,
                covers=[
                    f"{p.other.pk}-{p.match.pk}:{pk}" for _, p in group for pk in p.referee_ids
                ],
                stage=stage,
                title=title,
                hint=hint,
                url=url,
                cap=Cap.REFEREES_MANAGE,
                due=min(p.other.scheduled_start for _, p in group),
            )
        )
    return out


def _hours_items(league, ctx, found) -> list:
    """Only what changed after the assignment: assigning somebody outside their hours warned
    then."""
    out = []
    for stage, group in _by(found.outside_hours, league, lambda m: m.stage).items():
        first, referees = group[0]
        names = _named(sorted(found.referee_names[pk] for _, pks in group for pk in pks))
        if len(group) == 1:
            title = (
                f"{names} {'is' if len(referees) == 1 else 'are'} assigned to {first.code} "
                "outside their hours"
            )
            start = _on(first.scheduled_start, ctx.tz)
            hint = f"{first.code} starts {start}. The match or their hours"
            url = _url(ctx, "soccer:match_edit", match=first)
        else:
            title = f"{len(group)} matches have a referee outside their hours ({stage.name})"
            hint = f"{names}. The matches or their hours"
            url = _problems_url(ctx, stage)
        out.append(
            _item(
                ctx,
                league,
                step=registry.REFEREE_HOURS,
                group=stage.pk,
                # With the start: another move asks again.
                covers=[
                    f"{match.pk}:{pk}:{int(match.scheduled_start.timestamp())}"
                    for match, pks in group
                    for pk in pks
                ],
                stage=stage,
                title=title,
                hint=hint
                + " changed after they were assigned. Assign somebody else, or dismiss this if "
                "they can still come.",
                url=url,
                cap=Cap.REFEREES_MANAGE,
                due=first.scheduled_start,
            )
        )
    return out


def _field_items(league, ctx, clashes) -> list:
    out = []
    rows = [(p.match, p) for p in clashes]
    for stage, group in _by(rows, league, lambda m: m.stage).items():
        first = group[0][1]
        fields = _named(p.match.field.name for _, p in group)
        if len(group) == 1:
            title = f"{first.other.code} and {first.match.code} are on {fields} at the same time"
            hint = (
                f"{first.other.code} starts {_on(first.other.scheduled_start, ctx.tz)}, "
                f"{first.match.code} {_on(first.match.scheduled_start, ctx.tz)}. "
            )
            url = _url(ctx, "soccer:match_schedule", match=first.match)
        else:
            matches = {m.pk for _, p in group for m in (p.other, p.match)}
            title = f"{len(matches)} overlapping matches share a field ({stage.name})"
            hint = f"{fields}. "
            url = _problems_url(ctx, stage)
        out.append(
            _item(
                ctx,
                league,
                step=registry.FIELD_OVERLAP,
                group=stage.pk,
                covers=[f"{p.other.pk}-{p.match.pk}" for _, p in group],
                stage=stage,
                title=title,
                hint=hint + "Move one of them to another field or time.",
                url=url,
                cap=Cap.SCHEDULE_EDIT,
                due=min(p.other.scheduled_start for _, p in group),
            )
        )
    return out


def _early_items(league, ctx, early) -> list:
    """Dismissing it is the clearance (``soccer.schedule.clearance``)."""
    out = []
    rows = [(p.match, p) for p in early]
    for stage, group in _by(rows, league, lambda m: m.stage).items():
        matches = list({match.pk: match for match, _ in group}.values())
        first = group[0][1]
        feeders = _named(p.other.code for _, p in group)
        if len(matches) == 1:
            title = f"{first.match.code} starts before {feeders} has ended"
            ends = _on(max(problems.end_of(p.other) for _, p in group), ctx.tz)
            hint = f"It starts {_on(first.match.scheduled_start, ctx.tz)}, {feeders} ends {ends}. "
            url = _url(ctx, "soccer:match_schedule", match=first.match)
        else:
            title = f"{len(matches)} matches of {stage.name} start before their teams are known"
            hint = f"{_named(m.code for m in matches)} wait for {feeders}. "
            url = _problems_url(ctx, stage)
        what = "it" if len(matches) == 1 else "them"
        out.append(
            _item(
                ctx,
                league,
                step=clearance.STEP,
                group=stage.pk,
                covers={clearance.key(p) for _, p in group},
                stage=stage,
                title=title,
                hint=f"{hint}Move {what}, or clear {what} as planned. Until then, nothing new "
                f"about {what} is published.",
                url=url,
                cap=Cap.SCHEDULE_EDIT,
                clearance=True,
                due=min(m.scheduled_start for m in matches),
            )
        )
    return out


def _calendar_items(league, ctx, clashes) -> list:
    out = []
    rows = [(p.match, p) for p in clashes]
    for stage, group in _by(rows, league, lambda m: m.stage).items():
        matches = list({match.pk: match for match, _ in group}.values())
        names = _named(p.detail for _, p in group)
        if len(matches) == 1:
            (match,) = matches
            kinds = {p.kind for _, p in group}
            on_field = kinds == {registry.FIELD_EVENT_OVERLAP}
            title = f"{match.code} overlaps {names}{' on its field' if on_field else ''}"
            hint = f"The match starts {_on(match.scheduled_start, ctx.tz)}. "
            url = _url(ctx, "soccer:match_schedule", match=match)
        else:
            title = f"{len(matches)} matches of {league.abbrev} {stage.name} overlap calendar items"
            hint = f"{_named(m.code for m in matches)}: {names}. "
            url = _problems_url(ctx, stage)
        out.append(
            _item(
                ctx,
                league,
                step="calendar_overlap",
                group=stage.pk,
                covers={f"{p.match.pk}:{_digest(p.detail, p.event_start)}" for _, p in group},
                stage=stage,
                title=title,
                hint=hint + "Move one of them, or dismiss this if both can happen.",
                url=url,
                cap=Cap.SCHEDULE_EDIT,
                due=min(m.scheduled_start for m in matches),
            )
        )
    return out


def _unfilled_items(league, ctx, rows) -> list:
    out = []
    for stage, group in _by(rows, league, lambda m: m.stage).items():
        matches = list({match.pk: match for match, _, _ in group}.values())
        feeders = _named(
            f"{feeder.code} ({feeder.get_status_display().lower()})" for _, _, feeder in group
        )
        if len(matches) == 1:
            (match,) = matches
            missing = "a team" if len(group) == 1 else "both teams"
            title = f"{match.code} still waits for {missing}"
            url = _url(ctx, "soccer:match_edit", match=match) + "#match-teams"
        else:
            title = f"{len(matches)} matches of {league.abbrev} {stage.name} still wait for teams"
            url = _url(ctx, "tournament:entry_list", league, stage)
        # A cancelled match has no time of its end: the line then shows at once.
        ended = [feeder.reported_at for _, _, feeder in group]
        out.append(
            _item(
                ctx,
                league,
                step="unfilled_match",
                since=None if None in ended else min(ended),
                group=stage.pk,
                covers=[f"{m.pk}:{side}:{f.pk}:{f.status}" for m, side, f in group],
                stage=stage,
                title=title,
                hint=(
                    f"{'It waits' if len(matches) == 1 else 'They wait'} for {feeders}. "
                    "Pick the team on the match page, or cancel the match."
                ),
                url=url,
                cap=Cap.SCHEDULE_EDIT,
                during_event=True,
                due=ctx.now,
            )
        )
    return out
