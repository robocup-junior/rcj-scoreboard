"""Team events: overlap warnings (games, Rescue runs, other events, tables and people).

Soccer imports this module, so it imports soccer and rescue only inside functions.
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Q

from core import audience as audience_module
from core import audience_readers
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

#: A Rescue run stores only its start; it lasts its round's slot length (``RescueRound.
#: slot_minutes``). A run with no round counts as this long.
RESCUE_RUN_WINDOW = datetime.timedelta(minutes=12)
#: The longest a round's slot can be (the model's cap), for the pre-filter on run starts.
_LONGEST_RUN = datetime.timedelta(minutes=480)
#: The longest soccer slot the pre-filter allows for; the exact end is checked afterwards.
_LONGEST_MATCH = datetime.timedelta(hours=3)
#: Warning lines shown at most (a whole-league event can overlap hundreds of games).
WARNING_LIMIT = 25


def _hhmm(moment, tz) -> str:
    return f"{moment.astimezone(tz):%H:%M}"


def _span_label(start, end, tz) -> str:
    return f"{_hhmm(start, tz)}-{_hhmm(end, tz)}"


def _clash(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def run_end(run) -> datetime.datetime:
    """When a Rescue run ends: its start plus its round's slot length."""
    window = (
        datetime.timedelta(minutes=run.round.slot_minutes)
        if run.round_id is not None
        else RESCUE_RUN_WINDOW
    )
    return run.start_time + window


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
            Q(pk__in=referee_ids) | Q(user_id__in=user_ids), tournament=tournament
        ).select_related("user")
    )
    found = {}
    for ref in referees:
        email = ((ref.user.email if ref.user_id else ref.login_email) or "").strip().lower()
        person = Person(
            f"r{ref.pk}",
            f"{ref.first_name} {ref.last_name}".strip(),
            ref.pk,
            email,
            ref.user_id,
        )
        found[("r", ref.pk)] = person
        if ref.user_id:
            found[("u", ref.user_id)] = person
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
    tournament, probes: list[Probe], directory=None, *, compare_probes=False
) -> dict[object, list[EventWarning]]:
    """Warnings per probe key: games, Rescue runs and other events in the way.

    Everything is read in a handful of queries for all the probes together, so a series of
    150 slots is as cheap as one event.
    """
    from rescue.models import RescueRun
    from soccer.models import Match
    from soccer.schedule.autoplace import effective_match_duration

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

    games = []
    if watched_teams or field_ids or staff_referee_ids:
        games = list(
            Match.objects.filter(
                stage__league__tournament=tournament,
                scheduled_start__gte=lo - _LONGEST_MATCH,
                scheduled_start__lt=hi,
                is_bye=False,
            )
            .filter(
                Q(home_team_id__in=watched_teams)
                | Q(away_team_id__in=watched_teams)
                | Q(field_id__in=field_ids)
                | Q(match_referees__referee_id__in=staff_referee_ids)
            )
            .distinct()
            .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
            )
        )
    runs = (
        list(
            RescueRun.objects.filter(
                stage__league__tournament=tournament,
                team_id__in=watched_teams,
                start_time__gte=lo - _LONGEST_RUN,
                start_time__lt=hi,
            )
            .exclude(status=RescueRun.Status.CANCELLED)
            .select_related("round")
        )
        if watched_teams
        else []
    )
    assigned: dict[int, set[int]] = defaultdict(set)
    if staff_referee_ids and games:
        from soccer.models import MatchReferee

        for match_id, referee_id in MatchReferee.objects.filter(
            match_id__in=[m.pk for m in games], referee_id__in=staff_referee_ids
        ).values_list("match_id", "referee_id"):
            assigned[match_id].add(referee_id)
    events = list(
        _blocking(tournament, lo, hi).prefetch_related(
            "teams", "leagues", "staff_referees", "staff_users", "fields"
        )
    )
    members = audiences(events)
    directory = directory or audience_module.Directory(tournament)

    for probe in probes:
        out = result[probe.key]
        crew = _probe_people(probe, people)
        for match in games:
            start = match.scheduled_start
            end = start + effective_match_duration(match)
            if not _clash(probe.starts_at, probe.ends_at, start, end):
                pad = probe.transition
                close = probe.team_ids & {match.home_team_id, match.away_team_id}
                if pad and close and _clash(probe.starts_at - pad, probe.ends_at + pad, start, end):
                    after = start >= probe.ends_at
                    gap = int(
                        (
                            (start - probe.ends_at) if after else (probe.starts_at - end)
                        ).total_seconds()
                        // 60
                    )
                    for team_id in sorted(close, key=names.get):
                        out.append(
                            EventWarning(
                                TEAM_TRANSITION,
                                f"{names[team_id]} has {match.code} at {_span_label(start, end, tz)}, "
                                f"{gap} min {'after' if after else 'before'} this slot "
                                f"(transition {int(pad.total_seconds() // 60)} min)",
                            )
                        )
                continue
            label = f"{match.code} at {_span_label(start, end, tz)}"
            for team_id in sorted(
                probe.team_ids & {match.home_team_id, match.away_team_id}, key=names.get
            ):
                out.append(EventWarning(TEAM_GAME, f"{names[team_id]} plays {label}"))
            if match.field_id is not None and match.field_id in probe.field_ids:
                out.append(
                    EventWarning(FIELD_GAME, f"{field_names[match.field_id]} is used by {label}")
                )
            for person in crew:
                if person.referee_id in assigned.get(match.pk, ()):
                    out.append(EventWarning(STAFF_REFEREEING, f"{person.name} referees {label}"))
                elif {match.home_team_id, match.away_team_id} & own_teams.get(person.key, set()):
                    out.append(EventWarning(STAFF_GAME, f"{person.name}'s team plays {label}"))
        for run in runs:
            for person in crew:
                if run.team_id in own_teams.get(person.key, ()) and _clash(
                    probe.starts_at, probe.ends_at, run.start_time, run_end(run)
                ):
                    out.append(
                        EventWarning(
                            STAFF_GAME,
                            f"{person.name}'s team {names[run.team_id]} has a Rescue run "
                            f"at {_hhmm(run.start_time, tz)}",
                        )
                    )
            if run.team_id in probe.team_ids and _clash(
                probe.starts_at,
                probe.ends_at,
                run.start_time,
                run_end(run),
            ):
                out.append(
                    EventWarning(
                        TEAM_RUN,
                        f"{names[run.team_id]} has a Rescue run at {_hhmm(run.start_time, tz)}",
                    )
                )
        for event in events:
            if event.pk == probe.exclude_pk or not _clash(
                probe.starts_at, probe.ends_at, event.starts_at, event.ends_at
            ):
                continue
            label = f"{event.name} at {_span_label(event.starts_at, event.ends_at, tz)}"
            for team_id in sorted(probe.team_ids & members[event.pk], key=names.get):
                out.append(EventWarning(TEAM_EVENT, f"{names[team_id]} is also in {label}"))
            for shared in sorted(probe.field_ids & event.field_ids, key=field_names.get):
                out.append(EventWarning(FIELD_EVENT, f"{field_names[shared]} is held by {label}"))
            referee_ids = audience_readers.referee_ids(event, directory)
            user_ids = audience_readers.user_ids(event, directory)
            for person in crew:
                if person.referee_id in referee_ids or (
                    person.user_id is not None and person.user_id in user_ids
                ):
                    out.append(EventWarning(STAFF_EVENT, f"{person.name} also runs {label}"))
        for other in probes if compare_probes else ():
            if other is probe or not _clash(
                probe.starts_at, probe.ends_at, other.starts_at, other.ends_at
            ):
                continue
            label = f"another proposed calendar item at {_span_label(other.starts_at, other.ends_at, tz)}"
            for team_id in sorted(probe.team_ids & other.team_ids, key=names.get):
                out.append(EventWarning(TEAM_EVENT, f"{names[team_id]} is also in {label}"))
            for shared in sorted(probe.field_ids & other.field_ids, key=field_names.get):
                out.append(EventWarning(FIELD_EVENT, f"{field_names[shared]} is held by {label}"))
            other_crew = _probe_people(other, people)
            for person in crew:
                if person in other_crew:
                    out.append(EventWarning(STAFF_EVENT, f"{person.name} also runs {label}"))
    return result


def conflict_count(tournament, events: list[TeamEvent]) -> dict[int, int]:
    """``{event pk: number of overlap warnings}`` for the host list's conflicts column."""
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
