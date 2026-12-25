"""The filters of the Activity page and its CSV: ``FILTERS`` holds one row per filter, and
``ActivityFilter`` is what a visitor picked."""

import datetime
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial, reduce
from operator import or_
from typing import Any
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db.models import Q, QuerySet

from core.activity.backfill import pending
from core.activity.tags import ACCESS, EVENTS, GAMEPLAY, ID_KEYS, SETUP, SOURCES
from core.ids import parse_pk, parse_pks
from core.models import Team, Tournament, tournament_tz


def tournament_entries(tournament: Tournament) -> QuerySet[LogEntry]:
    """Entries stamped with this tournament; pre-launch rows carry no stamp and stay hidden."""
    return LogEntry.objects.filter(additional_data__tournament_id=tournament.pk)


#: The ``cat=`` token for entries written by an import (a source, not a category: it is ORed
#: with the ticked categories, so ``cat=setup,imports`` is "setup, plus anything imported").
IMPORTS = "imports"
CATEGORY_LABELS = {
    GAMEPLAY: "Gameplay",
    SETUP: "Setup",
    ACCESS: "Permissions",
    IMPORTS: "Imports",
}
#: ``event=`` also takes the action columns.
ACTION_EVENTS = {
    "created": LogEntry.Action.CREATE,
    "updated": LogEntry.Action.UPDATE,
    "deleted": LogEntry.Action.DELETE,
}
SOURCE_LABELS = {
    "web": "Web",
    "referee_app": "Referee app",
    "import": "Import",
    "cli": "Command line",
    "portal": "Portal link",
    "ical": "Calendar feed",
    "system": "System",
}
#: How long the answers that scan the tournament's whole log are kept.
SCAN_CACHE_SECONDS = 60
_MATCH_CODE = re.compile(r"^[^\x00-\x1f\x7f]{1,40}$")


def involves_q(key: str, value: int) -> Q:
    """Entries whose ``additional_data["involves"][key]`` list holds ``value``.

    ``key`` is a code constant (``league_ids``...) and ``value`` an int, so any
    other name is a mistake. The containment operator uses the GIN index.
    """
    if key not in ID_KEYS or not isinstance(value, int):
        raise ValueError(f"not an involvement filter: {key!r}={value!r}")
    return Q(additional_data__involves__contains={key: [value]})


def unindexed_entries_exist(tournament: Tournament) -> bool:
    """Whether older entries still wait for ``backfill_activity_tags``.

    Proving "none" scans the tournament's entries, so the answer is cached for a minute
    instead of being worked out on every page view and every paged click.
    """
    key = f"activity-unindexed:{tournament.pk}"
    answer = cache.get(key)
    if answer is None:
        answer = pending(tournament_id=tournament.pk).exists()
        cache.set(key, answer, SCAN_CACHE_SECONDS)
    return answer


@dataclass(frozen=True)
class _Filter:
    """One filter of the page."""

    #: The GET name, and the ``ActivityFilter`` attribute that holds the picked value.
    name: str
    attr: str
    #: A raw string to its canonical one; ``None`` when invalid or not of this tournament.
    clean: Callable[[Tournament, str], str | None]
    #: The entries a value keeps; days are read in the zone.
    narrow: Callable[[Any, ZoneInfo], Q]
    #: A canonical string to the value.
    parse: Callable[[str], Any] = str
    #: Takes several values (``?team=1&team=2`` or ``?team=1,2``).
    multi: bool = False


def _column(name: str, attr: str, column: str) -> _Filter:
    """An id that some entry of the tournament holds in ``column``."""

    def clean(tournament, raw):
        pk = parse_pk(raw)
        known = pk and tournament_entries(tournament).filter(**{column: pk}).exists()
        return str(pk) if known else None

    return _Filter(name, attr, clean, lambda pk, tz: Q(**{column: pk}), parse=int)


def _involved(kind: str, rows: Callable[[Tournament], QuerySet]) -> _Filter:
    """Ids of ``rows``, or of deleted ones that the tournament's entries still name; an entry
    that involves any of the picked ones is kept."""
    key = f"{kind}_ids"

    def any_of(pks):
        return reduce(or_, (involves_q(key, pk) for pk in pks))

    def clean(tournament, raw):
        wanted = set(parse_pks(raw.split(",")))
        known = set(rows(tournament).filter(pk__in=wanted).values_list("pk", flat=True))
        if missing := wanted - known:
            historical = tournament_entries(tournament).filter(any_of(missing))
            for ids in historical.values_list(f"additional_data__involves__{key}", flat=True):
                if isinstance(ids, list):
                    known |= missing.intersection(ids)
        return ",".join(map(str, sorted(known))) or None

    def parse(value):
        return tuple(map(int, value.split(",")))

    return _Filter(kind, f"{kind}s", clean, lambda pks, tz: any_of(pks), parse, multi=True)


def _choice(name: str, allowed, narrow) -> _Filter:
    return _Filter(name, name, lambda tournament, raw: raw if raw in allowed else None, narrow)


def _day(name: str, narrow) -> _Filter:
    def clean(tournament, raw):
        try:
            return str(datetime.date.fromisoformat(raw))
        except ValueError:
            return None

    return _Filter(name, f"date_{name}", clean, narrow, parse=datetime.date.fromisoformat)


def _midnight(day: datetime.date, tz, *, days_after: int = 0) -> datetime.datetime | None:
    """Start of ``day`` (+ ``days_after``) in ``tz`` as UTC; ``None`` (no bound) when that
    falls outside what ``datetime`` can hold, e.g. ``?to=9999-12-31``."""
    try:
        day += datetime.timedelta(days=days_after)
        return datetime.datetime.combine(day, datetime.time(), tz).astimezone(datetime.UTC)
    except OverflowError:
        return None


def _since(day, tz) -> Q:
    start = _midnight(day, tz)
    return Q(timestamp__gte=start) if start else Q()


def _until(day, tz) -> Q:
    end = _midnight(day, tz, days_after=1)
    return Q(timestamp__lt=end) if end else Q()


def _clean_match(tournament, raw) -> str | None:
    return raw if _MATCH_CODE.match(raw) else None


def _clean_categories(tournament, raw) -> str | None:
    picked = {token.strip() for token in raw.split(",")}
    return ",".join(c for c in CATEGORY_LABELS if c in picked) or None


def _of_event(event, tz) -> Q:
    if event in ACTION_EVENTS:
        return Q(action=ACTION_EVENTS[event])
    return Q(additional_data__event=event)


def _of_categories(categories, tz) -> Q:
    wanted = Q(additional_data__category__in=[c for c in categories if c != IMPORTS])
    return wanted | Q(additional_data__source="import") if IMPORTS in categories else wanted


FILTERS = (
    _column("who", "actor_id", "actor_id"),
    _column("what", "kind", "content_type_id"),
    _day("from", _since),
    _day("to", _until),
    _involved("league", lambda tournament: tournament.leagues),
    _involved("team", lambda tournament: Team.objects.filter(league__tournament=tournament)),
    _involved("referee", lambda tournament: tournament.referees),
    _involved("field", lambda tournament: tournament.fields),
    _Filter(
        "match",
        "match",
        _clean_match,
        lambda code, tz: Q(additional_data__involves__match_code__iexact=code),
    ),
    _choice("source", SOURCES, lambda source, tz: Q(additional_data__source=source)),
    _choice("event", (*ACTION_EVENTS, *EVENTS), _of_event),
    _Filter(
        "cat",
        "categories",
        _clean_categories,
        _of_categories,
        parse=lambda value: tuple(value.split(",")),
        multi=True,
    ),
)
MULTI_FIELDS = frozenset(f.name for f in FILTERS if f.multi)


@dataclass(frozen=True)
class ActivityFilter:
    """The picked filters; ``None`` or empty means all."""

    actor_id: int | None = None
    kind: int | None = None  # ContentType pk
    date_from: datetime.date | None = None
    date_to: datetime.date | None = None
    leagues: tuple[int, ...] = ()
    teams: tuple[int, ...] = ()
    referees: tuple[int, ...] = ()
    fields: tuple[int, ...] = ()
    match: str | None = None  # a match code
    source: str | None = None
    event: str | None = None  # created / updated / deleted, or a named event
    categories: tuple[str, ...] = ()

    @staticmethod
    def cleaners(tournament: Tournament) -> dict[str, Callable[[str], str | None]]:
        """Per GET name, a function from a raw string to its canonical string, or ``None`` if
        invalid or not of this tournament. The canonical strings are what is saved and what
        ``from_clean`` reads."""
        return {f.name: partial(f.clean, tournament) for f in FILTERS}

    @classmethod
    def from_clean(cls, values: Mapping[str, str]) -> ActivityFilter:
        """Build from canonical strings (see ``cleaners``); nothing is checked again."""
        return cls(**{f.attr: f.parse(values[f.name]) for f in FILTERS if f.name in values})

    @classmethod
    def from_query(cls, query, tournament: Tournament) -> ActivityFilter:
        """Parse the GET names; anything invalid or foreign is dropped."""
        values = {}
        for f in FILTERS:
            raw = (
                ",".join(query.getlist(f.name))
                if f.multi and hasattr(query, "getlist")
                else query.get(f.name, "")
            ).strip()
            if raw and (cleaned := f.clean(tournament, raw)):
                values[f.name] = cleaned
        return cls.from_clean(values)

    def query_params(self) -> dict[str, str]:
        """The active filters as querystring parameters (page links and the CSV link)."""
        return {
            f.name: ",".join(map(str, value)) if f.multi else str(value)
            for f, value in self._active()
        }

    def _active(self):
        return [(f, value) for f in FILTERS if (value := getattr(self, f.attr)) not in (None, ())]

    @property
    def category_ignored(self) -> bool:
        """Whether the categories are not applied: looking at a team, a referee or a game shows
        every line about it, whatever its category."""
        return bool(self.categories and (self.teams or self.referees or self.match))

    def entries(self, tournament: Tournament) -> QuerySet[LogEntry]:
        """The tournament's entries that pass every filter, newest first."""
        tz = tournament_tz(tournament)
        entries = tournament_entries(tournament)
        for f, value in self._active():
            if f.name != "cat" or not self.category_ignored:
                entries = entries.filter(f.narrow(value, tz))
        return entries.select_related("actor", "content_type").order_by("-timestamp", "-pk")


def _named_events(tournament: Tournament, entries) -> set:
    """The event names the tournament's log holds. A distinct over a JSON key scans the log, so
    it is cached for a minute like the pending flag."""
    key = f"activity-events:{tournament.pk}"
    names = cache.get(key)
    if names is None:
        names = list(
            entries.filter(additional_data__event__isnull=False)
            .values_list("additional_data__event", flat=True)
            .distinct()
        )
        cache.set(key, names, SCAN_CACHE_SECONDS)
    return set(names)


def filter_choices(tournament: Tournament) -> dict:
    entries = tournament_entries(tournament)
    actors = get_user_model().objects.filter(pk__in=entries.values("actor_id")).order_by("email")
    kinds = ContentType.objects.filter(pk__in=entries.values("content_type_id"))
    teams: dict = {}
    for team in (
        Team.objects.filter(league__tournament=tournament)
        .select_related("league")
        .order_by("league__order", "league__abbrev", "name", "pk")
    ):
        teams.setdefault(team.league, []).append(team)
    named = _named_events(tournament, entries)
    return {
        "actors": list(actors),
        "kinds": sorted(((kind.pk, kind.name) for kind in kinds), key=lambda pair: pair[1]),
        "leagues": list(tournament.leagues.order_by("order", "abbrev")),
        "teams": list(teams.items()),
        "referees": list(
            tournament.referees.select_related("person").order_by(
                "person__last_name", "person__first_name", "pk"
            )
        ),
        "fields": list(tournament.fields.order_by("name", "pk")),
        "events": [(e, e.replace("_", " ").capitalize()) for e in EVENTS if e in named],
        "actions": [(name, name.capitalize()) for name in ACTION_EVENTS],
        "sources": list(SOURCE_LABELS.items()),
        "categories": list(CATEGORY_LABELS.items()),
    }
