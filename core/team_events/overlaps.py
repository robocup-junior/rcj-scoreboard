"""Team events: overlap warnings (games, Rescue runs, other events, tables and people).

Soccer imports this module, so it imports soccer and rescue only inside functions.
"""

from __future__ import annotations

import zoneinfo
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property, partial
from operator import attrgetter

from django.db.models import Q
from django.utils.text import format_lazy
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core import audience as audience_module
from core import audience_readers
from core.calendar.busy import holds
from core.models import Field, Team, TeamContact
from core.team_events.models import TeamEvent
from core.team_events.service import (
    FIELD_EVENT,
    FIELD_GAME,
    STAFF_EVENT,
    STAFF_GAME,
    STAFF_REFEREEING,
    TEAM_EVENT,
    TEAM_GAME,
    TEAM_RUN,
    TEAM_TRANSITION,
    EventWarning,
    Probe,
    _blocking,
    audiences,
)

#: Warning lines shown at most (a whole-league event can overlap hundreds of games).
WARNING_LIMIT = 25


def _clock(moment, tz) -> str:
    return f"{moment.astimezone(tz):%H:%M %Z}"


def _span_label(start, end, tz) -> str:
    return f"{start.astimezone(tz):%H:%M}-{_clock(end, tz)}"


# The texts are lazy: the reader's language on the page, English in the Activity log.


def _at(item, time):
    return format_lazy(_("{item} at {time}"), item=item, time=time)


def _also_in(team, item):
    return format_lazy(_("{team} is also in {item}"), team=team, item=item)


def _held_by(field, item):
    return format_lazy(_("{field} is held by {item}"), field=field, item=item)


def _also_runs(person, item):
    return format_lazy(_("{person} also runs {item}"), person=person, item=item)


def _clash(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


class _Taken:
    """What a calendar item, saved or proposed (``probe``), keeps busy and how a warning names it.
    ``crew()`` gives the referee and account ids of the people running it, read when first asked."""

    def __init__(self, item, name, team_ids, crew, *, pk=None, probe=None):
        self.start, self.end, self.field_ids = item.starts_at, item.ends_at, item.field_ids
        self.name, self.team_ids, self.pk, self.probe = name, team_ids, pk, probe
        self._crew = crew

    @cached_property
    def crew(self) -> tuple[set[int], set[int]]:
        return self._crew()

    def has(self, person: Person) -> bool:
        referee_ids, user_ids = self.crew
        return person.referee_id in referee_ids or (
            person.user_id is not None and person.user_id in user_ids
        )


@dataclass(frozen=True)
class Person:
    """Someone running an event: a referee row, an account, or both (one person)."""

    key: str
    name: str
    referee_id: int | None
    email: str
    user_id: int | None = None


def staff_people(tournament, referee_ids: Iterable[int], user_ids: Iterable[int]) -> dict:
    """``{("r", pk) | ("u", pk): Person}`` for the given referees and accounts.

    An account that is also a referee of this tournament is the same person as that referee,
    so one ``Person`` answers to both keys.
    """
    from core.models import User
    from soccer.models import Referee

    referee_ids, user_ids = set(referee_ids), set(user_ids)
    if not referee_ids and not user_ids:
        return {}
    referees = list(
        Referee.objects.filter(
            Q(pk__in=referee_ids) | Q(person__user_id__in=user_ids), tournament=tournament
        ).select_related("person__user")
    )
    found = {}
    for ref in referees:
        user_id = ref.person.user_id
        email = ((ref.person.user.email if user_id else ref.person.email) or "").strip().lower()
        person = Person(f"r{ref.pk}", ref.person.full_name.strip(), ref.pk, email, user_id)
        found[("r", ref.pk)] = person
        if user_id:
            found[("u", user_id)] = person
    for user in User.objects.filter(pk__in=user_ids):
        if ("u", user.pk) not in found:
            label = user.get_full_name() or user.email
            found[("u", user.pk)] = Person(
                f"u{user.pk}", label, None, (user.email or "").lower(), user.pk
            )
    return found


def _probe_people(probe: Probe, people: dict) -> list[Person]:
    chosen = {
        people[key]
        for key in [("r", pk) for pk in probe.staff_referee_ids]
        + [("u", pk) for pk in probe.staff_user_ids]
        if key in people
    }
    return sorted(chosen, key=lambda person: (person.name, person.key))


def overlap_warnings(
    tournament,
    probes: list[Probe],
    directory=None,
    *,
    compare_probes=False,
    without=frozenset(),
) -> dict[object, list[EventWarning]]:
    """Warnings per probe key: games, Rescue runs and other events in the way, but the events
    whose pk is in ``without``. With ``compare_probes`` the probes are in each other's way too.

    Everything is read in a handful of queries for all the probes together, so a series of
    150 slots is as cheap as one event.
    """
    result: dict[object, list[EventWarning]] = {probe.key: [] for probe in probes}
    if not probes:
        return result
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    lo = min(p.starts_at - p.transition for p in probes)
    hi = max(p.ends_at + p.transition for p in probes)
    team_ids = set().union(*(p.team_ids for p in probes))
    field_ids = set().union(*(p.field_ids for p in probes))
    people = staff_people(
        tournament,
        set().union(*(p.staff_referee_ids for p in probes)),
        set().union(*(p.staff_user_ids for p in probes)),
    )
    # A person running an event who is also a team's contact has that team's games and runs
    # of their own.
    own_teams: dict[str, set[int]] = defaultdict(set)
    emails = {person.email: person for person in people.values() if person.email}
    if emails:
        from django.db.models.functions import Lower

        for team_id, email in (
            TeamContact.objects.filter(team__league__tournament=tournament)
            .annotate(lowered=Lower("email"))
            .filter(lowered__in=list(emails))
            .values_list("team_id", "lowered")
        ):
            own_teams[emails[email].key].add(team_id)
    own_team_ids = set().union(*own_teams.values()) if own_teams else set()
    watched_teams = team_ids | own_team_ids
    staff_referee_ids = {p.referee_id for p in people.values() if p.referee_id is not None}
    names = dict(Team.objects.filter(pk__in=watched_teams).values_list("pk", "name"))
    field_names = dict(Field.objects.filter(pk__in=field_ids).values_list("pk", "name"))

    # Matches and runs on the probes' locations, of their teams or the staff's own teams, or
    # with their people on them (core.calendar.busy).
    held = holds(
        tournament,
        lo,
        hi,
        location_ids=field_ids,
        team_ids=watched_teams,
        user_ids={p.user_id for p in people.values() if p.user_id is not None},
        referee_ids=staff_referee_ids,
    )
    events = list(
        _blocking(tournament, lo, hi, without=without).prefetch_related(
            "teams", "leagues", "staff_referees", "staff_users", "fields"
        )
    )
    members = audiences(events)
    directory = directory or audience_module.Directory(tournament)

    def crew_of(event):
        return (
            audience_readers.referee_ids(event, directory),
            audience_readers.user_ids(event, directory),
        )

    taken = [
        _Taken(event, event.name, members[event.pk], partial(crew_of, event), pk=event.pk)
        for event in events
    ]
    if compare_probes:
        taken += [
            _Taken(
                other,
                other.name or _("another proposed calendar item"),
                other.team_ids,
                partial(attrgetter("staff_referee_ids", "staff_user_ids"), other),
                probe=other,
            )
            for other in probes
            if other.blocks
        ]
        if any(probe.name for probe in probes):  # in the order the calendar has once saved
            taken.sort(key=attrgetter("start"))

    for probe in probes:
        out = result[probe.key]
        crew = _probe_people(probe, people)
        for hold in held:
            if not hold.clashes(probe.starts_at, probe.ends_at):
                continue
            label = _at(hold.label, _span_label(hold.start, hold.end, tz))
            if hold.location_id in probe.field_ids:
                text = format_lazy(
                    _("{field} is used by {item}"), field=field_names[hold.location_id], item=label
                )
                out.append(EventWarning(FIELD_GAME, text))
            doing = (
                _("{person} referees {item}")
                if hold.kind == "match"
                else _("{person} is on {item}")
            )
            for person in crew:
                if person.referee_id in hold.referee_ids or person.user_id in hold.user_ids:
                    text = format_lazy(doing, person=person.name, item=label)
                    out.append(EventWarning(STAFF_REFEREEING, text))
        for match in (hold for hold in held if hold.kind == "match"):
            start, end = match.start, match.end
            if not _clash(probe.starts_at, probe.ends_at, start, end):
                pad = probe.transition
                close = probe.team_ids & match.team_ids
                if pad and close and _clash(probe.starts_at - pad, probe.ends_at + pad, start, end):
                    after = start >= probe.ends_at
                    gap = int(
                        (
                            (start - probe.ends_at) if after else (probe.starts_at - end)
                        ).total_seconds()
                        // 60
                    )
                    sentence = (
                        _(
                            "{team} has {match} at {time}, {gap} min after this slot "
                            "(transition {transition} min)"
                        )
                        if after
                        else _(
                            "{team} has {match} at {time}, {gap} min before this slot "
                            "(transition {transition} min)"
                        )
                    )
                    for team_id in sorted(close, key=names.get):
                        text = format_lazy(
                            sentence,
                            team=names[team_id],
                            match=match.label,
                            time=_span_label(start, end, tz),
                            gap=gap,
                            transition=int(pad.total_seconds() // 60),
                        )
                        out.append(EventWarning(TEAM_TRANSITION, text))
                continue
            label = _at(match.label, _span_label(start, end, tz))
            for team_id in sorted(probe.team_ids & match.team_ids, key=names.get):
                text = format_lazy(_("{team} plays {match}"), team=names[team_id], match=label)
                out.append(EventWarning(TEAM_GAME, text))
            for person in crew:
                if match.team_ids & own_teams.get(person.key, set()):
                    text = format_lazy(
                        _("{person}'s team plays {match}"), person=person.name, match=label
                    )
                    out.append(EventWarning(STAFF_GAME, text))
        for run in (hold for hold in held if hold.kind == "run" and hold.team_ids):
            if not run.clashes(probe.starts_at, probe.ends_at):
                continue
            (team_id,) = run.team_ids
            for person in crew:
                if team_id in own_teams.get(person.key, ()):
                    text = format_lazy(
                        _("{person}'s team {team} has a Rescue run at {time}"),
                        person=person.name,
                        team=names[team_id],
                        time=_clock(run.start, tz),
                    )
                    out.append(EventWarning(STAFF_GAME, text))
            if team_id in probe.team_ids:
                text = format_lazy(
                    _("{team} has a Rescue run at {time}"),
                    team=names[team_id],
                    time=_clock(run.start, tz),
                )
                out.append(EventWarning(TEAM_RUN, text))
        for item in taken:
            if item.probe is probe or (item.pk is not None and item.pk == probe.exclude_pk):
                continue
            if not _clash(probe.starts_at, probe.ends_at, item.start, item.end):
                continue
            label = _at(item.name, _span_label(item.start, item.end, tz))
            for team_id in sorted(probe.team_ids & item.team_ids, key=names.get):
                out.append(EventWarning(TEAM_EVENT, _also_in(names[team_id], label)))
            for shared in sorted(probe.field_ids & item.field_ids, key=field_names.get):
                out.append(EventWarning(FIELD_EVENT, _held_by(field_names[shared], label)))
            for person in crew:
                if item.has(person):
                    out.append(EventWarning(STAFF_EVENT, _also_runs(person.name, label)))
    return result


def conflict_count(tournament, events: list[TeamEvent], *, without=frozenset()) -> dict[int, int]:
    """``{event pk: number of overlap warnings}`` for the host list's conflicts column, not
    counting the events whose pk is in ``without``."""
    members = audiences(events)
    directory = audience_module.Directory(tournament)
    probes = [
        Probe(
            key=event.pk,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            team_ids=frozenset(members[event.pk] if event.warns else ()),
            field_ids=event.field_ids,
            exclude_pk=event.pk,
            staff_referee_ids=frozenset(audience_readers.referee_ids(event, directory)),
            staff_user_ids=frozenset(audience_readers.user_ids(event, directory)),
        )
        for event in events
        if not event.is_cancelled and not event.is_info and not event.is_venue
    ]
    return {
        key: len(found)
        for key, found in overlap_warnings(tournament, probes, directory, without=without).items()
    }


def summarise(warnings: list[EventWarning], limit: int = WARNING_LIMIT) -> list[str]:
    """Display lines: duplicates dropped, and a "and N more" line past ``limit``."""
    seen, lines = set(), []
    for item in warnings:
        if item.text not in seen:
            seen.add(item.text)
            lines.append(str(item.text))
    if len(lines) > limit:
        lines = [*lines[:limit], gettext("... and %(n)s more") % {"n": len(lines) - limit}]
    return lines
