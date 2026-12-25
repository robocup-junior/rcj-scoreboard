"""Team events: overlap warnings (games, Rescue runs, other events, tables and people).

Soccer imports this module, so it imports soccer and rescue only inside functions.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Q

from core.audience import Directory, people_reached
from core.calendar.busy import holds
from core.models import Field, Team, TeamContact, tournament_tz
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


def _clash(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def _in_the_way(probe, item) -> bool:
    return _clash(probe.starts_at, probe.ends_at, item.starts_at, item.ends_at)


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


def _own_teams(tournament, people: Iterable[Person]) -> dict[str, set[int]]:
    """``{Person.key: team ids}``: the teams each of ``people`` is a contact of."""
    from django.db.models.functions import Lower

    own: dict[str, set[int]] = defaultdict(set)
    emails = {person.email: person for person in people if person.email}
    if emails:
        for team_id, email in (
            TeamContact.objects.filter(team__league__tournament=tournament)
            .annotate(lowered=Lower("email"))
            .filter(lowered__in=list(emails))
            .values_list("team_id", "lowered")
        ):
            own[emails[email].key].add(team_id)
    return own


@dataclass(frozen=True)
class _Clashes:
    """The warnings of one probe and the people running it (``crew``), one method per kind of
    thing in the way, from what ``overlap_warnings`` read for all the probes."""

    tz: object
    teams: dict[int, str]  # the names
    fields: dict[int, str]
    own_teams: dict[str, set[int]]

    def held(self, probe, crew, held):
        """Its locations and its people are on a match or run."""
        for hold in held:
            if not hold.clashes(probe.starts_at, probe.ends_at):
                continue
            label = f"{hold.label} at {_span_label(hold.start, hold.end, self.tz)}"
            if hold.location_id in probe.field_ids:
                yield EventWarning(
                    FIELD_GAME, f"{self.fields[hold.location_id]} is used by {label}"
                )
            for person in crew:
                if person.referee_id in hold.referee_ids or person.user_id in hold.user_ids:
                    doing = "referees" if hold.kind == "match" else "is on"
                    yield EventWarning(STAFF_REFEREEING, f"{person.name} {doing} {label}")

    def match(self, probe, crew, match):
        """Its teams or its people's own teams play, or its teams do within the transition."""
        teams = sorted(probe.team_ids & match.team_ids, key=self.teams.get)
        label = f"{match.label} at {_span_label(match.start, match.end, self.tz)}"
        if match.clashes(probe.starts_at, probe.ends_at):
            for team_id in teams:
                yield EventWarning(TEAM_GAME, f"{self.teams[team_id]} plays {label}")
            for person in crew:
                if match.team_ids & self.own_teams.get(person.key, set()):
                    yield EventWarning(STAFF_GAME, f"{person.name}'s team plays {label}")
            return
        pad = probe.transition
        if not pad or not match.clashes(probe.starts_at - pad, probe.ends_at + pad):
            return
        after = match.start >= probe.ends_at
        gap = (match.start - probe.ends_at) if after else (probe.starts_at - match.end)
        for team_id in teams:
            yield EventWarning(
                TEAM_TRANSITION,
                f"{self.teams[team_id]} has {label}, {int(gap.total_seconds() // 60)} min "
                f"{'after' if after else 'before'} this slot "
                f"(transition {int(pad.total_seconds() // 60)} min)",
            )

    def run(self, probe, crew, run):
        """Its team or its people's own team has a Rescue run."""
        if not run.clashes(probe.starts_at, probe.ends_at):
            return
        for team_id in run.team_ids:
            text = f"{self.teams[team_id]} has a Rescue run at {_clock(run.start, self.tz)}"
            for person in crew:
                if team_id in self.own_teams.get(person.key, ()):
                    yield EventWarning(STAFF_GAME, f"{person.name}'s team {text}")
            if team_id in probe.team_ids:
                yield EventWarning(TEAM_RUN, text)

    def item(self, probe, name, other, team_ids, people):
        """The calendar item ``other`` (a stored one or a proposed one), called ``name``, has its
        teams, its locations or some of the ``people`` running it."""
        label = f"{name} at {_span_label(other.starts_at, other.ends_at, self.tz)}"
        for team_id in sorted(probe.team_ids & team_ids, key=self.teams.get):
            yield EventWarning(TEAM_EVENT, f"{self.teams[team_id]} is also in {label}")
        for shared in sorted(probe.field_ids & other.field_ids, key=self.fields.get):
            yield EventWarning(FIELD_EVENT, f"{self.fields[shared]} is held by {label}")
        for person in people:
            yield EventWarning(STAFF_EVENT, f"{person.name} also runs {label}")


def overlap_warnings(
    tournament, probes: list[Probe], directory=None, *, compare_probes=False
) -> dict[object, list[EventWarning]]:
    """Warnings per probe key: games, Rescue runs and other events in the way
    (``compare_probes``: the other probes too).

    Everything is read in a handful of queries for all the probes together, so a series of
    150 slots is as cheap as one event.
    """
    result: dict[object, list[EventWarning]] = {probe.key: [] for probe in probes}
    if not probes:
        return result
    lo = min(p.starts_at - p.transition for p in probes)
    hi = max(p.ends_at + p.transition for p in probes)
    field_ids = set().union(*(p.field_ids for p in probes))
    people = staff_people(
        tournament,
        set().union(*(p.staff_referee_ids for p in probes)),
        set().union(*(p.staff_user_ids for p in probes)),
    )
    # A person running an event who is also a team's contact has that team's games and runs
    # of their own.
    own_teams = _own_teams(tournament, people.values())
    watched_teams = set().union(*(p.team_ids for p in probes), *own_teams.values())
    clashes = _Clashes(
        tournament_tz(tournament),
        dict(Team.objects.filter(pk__in=watched_teams).values_list("pk", "name")),
        dict(Field.objects.filter(pk__in=field_ids).values_list("pk", "name")),
        own_teams,
    )

    # Matches and runs on the probes' locations, of their teams or the staff's own teams, or
    # with their people on them (core.calendar.busy).
    held = holds(
        tournament,
        lo,
        hi,
        location_ids=field_ids,
        team_ids=watched_teams,
        user_ids={p.user_id for p in people.values() if p.user_id is not None},
        referee_ids={p.referee_id for p in people.values() if p.referee_id is not None},
    )
    events = list(
        _blocking(tournament, lo, hi).prefetch_related(
            "teams", "leagues", "staff_referees", "staff_users", "fields"
        )
    )
    members = audiences(events)
    directory = directory or Directory(tournament)

    for probe in probes:
        out = result[probe.key]
        crew = _probe_people(probe, people)
        out += clashes.held(probe, crew, held)
        for hold in held:  # the matches, then the runs
            out += getattr(clashes, hold.kind)(probe, crew, hold)
        for event in events:
            if event.pk != probe.exclude_pk and _in_the_way(probe, event):
                reached = people_reached(event, directory)
                also = [
                    person
                    for person in crew
                    if person.referee_id in reached.referee_ids
                    or (person.user_id is not None and person.user_id in reached.user_ids)
                ]
                out += clashes.item(probe, event.name, event, members[event.pk], also)
        for other in probes if compare_probes else ():
            if other is not probe and _in_the_way(probe, other):
                others = _probe_people(other, people)
                also = [person for person in crew if person in others]
                name = "another proposed calendar item"
                out += clashes.item(probe, name, other, other.team_ids, also)
    return result


def conflict_count(tournament, events: list[TeamEvent]) -> dict[int, int]:
    """``{event pk: number of overlap warnings}`` for the host list's conflicts column."""
    members = audiences(events)
    directory = Directory(tournament)
    probes = [
        Probe(
            key=event.pk,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            team_ids=frozenset(members[event.pk] if event.warns else ()),
            field_ids=event.field_ids,
            exclude_pk=event.pk,
            staff_referee_ids=frozenset(reached.referee_ids),
            staff_user_ids=frozenset(reached.user_ids),
        )
        for event in events
        if not event.is_cancelled and not event.is_info and not event.is_venue
        for reached in [people_reached(event, directory)]
    ]
    return {
        key: len(found) for key, found in overlap_warnings(tournament, probes, directory).items()
    }


def summarise(warnings: list[EventWarning], limit: int = WARNING_LIMIT) -> list[str]:
    """Display lines: duplicates dropped, and a "and N more" line past ``limit``."""
    seen, lines = set(), []
    for item in warnings:
        if item.text not in seen:
            seen.add(item.text)
            lines.append(item.text)
    if len(lines) > limit:
        lines = [*lines[:limit], f"... and {len(lines) - limit} more"]
    return lines
