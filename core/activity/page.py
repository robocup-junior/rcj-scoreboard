"""Query, filter and render helpers behind the host Activity page and its CSV."""

import copy
import datetime
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import reduce
from operator import or_
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry, _get_manager_from_settings
from auditlog.registry import auditlog
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import connection
from django.db.models import BooleanField, Prefetch, Q, QuerySet
from django.db.models.expressions import RawSQL
from django.utils import dateformat
from django.utils.encoding import smart_str

from core.activity.audit import (
    LINKS_EXACT,
    RECORD_VALUE_LIMIT,
    audited_fields,
    field_name,
    record_state,
)
from core.activity.tags import ACCESS, EVENTS, GAMEPLAY, ID_KEYS, SETUP, SOURCES
from core.models import Team, Tournament

logger = logging.getLogger(__name__)

#: action -> (label, pill class)
ACTIONS = {
    LogEntry.Action.CREATE: ("created", "ok"),
    LogEntry.Action.UPDATE: ("updated", "mute"),
    LogEntry.Action.DELETE: ("deleted", "warn"),
}

#: How an unset value (``None``, stored as ``"None"``, or blank) reads in a diff.
BLANK = "—"
#: Same format as the When column on the Activity page.
DATETIME_FORMAT = "D j M H:i"
#: How many of a created object's values the Change column shows.
SUMMARY_FIELDS = 3
#: Values that say nothing about a created / deleted object (empty JSON included).
_EMPTY_VALUES = frozenset({BLANK, "{}", "[]", "null"})


def tournament_entries(tournament: Tournament) -> QuerySet[LogEntry]:
    """Entries stamped with this tournament; pre-launch rows carry no stamp and stay hidden."""
    return LogEntry.objects.filter(additional_data__tournament_id=tournament.pk)


_MAX_DB_INT = 2**63 - 1  # larger ids overflow the database's integer binding


def _int_or_none(value) -> int | None:
    try:
        number = int(value)
    except TypeError, ValueError:
        return None
    return number if 0 < number <= _MAX_DB_INT else None


def _date_or_none(value) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(value)
    except TypeError, ValueError:
        return None


#: The ``cat=`` token for entries written by an import (a source, not a category: it is ORed
#: with the ticked categories, so ``cat=setup,imports`` is "setup, plus anything imported").
IMPORTS = "imports"
CATEGORY_CHOICES = (
    (GAMEPLAY, "Gameplay"),
    (SETUP, "Setup"),
    (ACCESS, "Permissions"),
    (IMPORTS, "Imports"),
)
CATEGORY_LABELS = dict(CATEGORY_CHOICES)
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
UNINDEXED_CACHE_SECONDS = 60
_MATCH_CODE = re.compile(r"^[^\x00-\x1f\x7f]{1,40}$")


def involves_q(key: str, value: int) -> Q:
    """Entries whose ``additional_data["involves"][key]`` list holds ``value``.

    ``key`` is a code constant (``league_ids``...) and ``value`` an int, so the raw SQL on
    SQLite takes no user text. Postgres uses the containment operator and its GIN index.
    """
    if key not in ID_KEYS or not isinstance(value, int):
        raise ValueError(f"not an involvement filter: {key!r}={value!r}")
    if connection.vendor == "postgresql":
        return Q(additional_data__involves__contains={key: [value]})
    return Q(
        RawSQL(  # ``key`` was checked against ID_KEYS above; the value is a parameter
            "EXISTS (SELECT 1 FROM json_each(auditlog_logentry.additional_data, "
            f"'$.involves.{key}') WHERE value = %s)",
            [value],
            output_field=BooleanField(),
        )
    )


def unindexed_entries_exist(tournament: Tournament) -> bool:
    """Whether older entries still wait for ``backfill_activity_tags``.

    Proving "none" scans the tournament's entries, so the answer is cached for a minute
    instead of being worked out on every page view and every paged click.
    """
    from core.activity.backfill import pending

    key = f"activity-unindexed:{tournament.pk}"
    answer = cache.get(key)
    if answer is None:
        answer = pending(tournament_id=tournament.pk).exists()
        cache.set(key, answer, UNINDEXED_CACHE_SECONDS)
    return answer


#: GET names that take several values (``?team=1&team=2`` or ``?team=1,2``).
MULTI_FIELDS = frozenset({"cat", "league", "team", "referee", "field"})


@dataclass(frozen=True)
class ActivityFilter:
    actor_id: int | None = None
    kind: int | None = None  # ContentType pk
    date_from: datetime.date | None = None
    date_to: datetime.date | None = None
    # Several may be picked (pick lists); empty means all. GET names stay league, team, ...
    leagues: tuple[int, ...] = ()
    teams: tuple[int, ...] = ()
    referees: tuple[int, ...] = ()
    fields: tuple[int, ...] = ()
    match: str | None = None  # a match code
    source: str | None = None
    event: str | None = None  # created / updated / deleted, or a named event
    categories: tuple[str, ...] = ()

    @classmethod
    def cleaners(cls, tournament: Tournament) -> dict[str, Callable[[str], str | None]]:
        """Per GET name, a function from a raw string to its canonical string, or ``None`` if
        invalid or not of this tournament. The canonical strings are what is saved and what
        ``from_clean`` reads."""
        entries = tournament_entries(tournament)

        def numbered(exists: Callable[[int], bool]):
            def clean(raw):
                number = _int_or_none(raw)
                return str(number) if number is not None and exists(number) else None

            return clean

        def numbered_list(exists_all: Callable[[list[int]], set[int]], key: str):
            """A comma list of live or retained historical ids from this tournament."""

            def clean(raw):
                numbers = [n for t in raw.split(",") if (n := _int_or_none(t.strip())) is not None]
                known = exists_all(numbers) if numbers else set()
                missing = set(numbers) - known
                if missing:
                    historical = entries.filter(
                        reduce(or_, (involves_q(key, n) for n in missing))
                    ).values_list(f"additional_data__involves__{key}", flat=True)
                    for ids in historical:
                        if isinstance(ids, list):
                            known.update(missing.intersection(ids))
                kept = sorted({n for n in numbers if n in known})
                return ",".join(map(str, kept)) or None

            return clean

        def choice(allowed):
            return lambda raw: raw if raw in allowed else None

        def categories(raw):
            picked = {token.strip() for token in raw.split(",")} & CATEGORY_LABELS.keys()
            return ",".join(c for c, _ in CATEGORY_CHOICES if c in picked) or None

        def match_code(raw):
            return raw if _MATCH_CODE.match(raw) else None

        def day(raw):
            return str(parsed) if (parsed := _date_or_none(raw)) else None

        return {
            "who": numbered(lambda n: entries.filter(actor_id=n).exists()),
            "what": numbered(lambda n: entries.filter(content_type_id=n).exists()),
            "from": day,
            "to": day,
            "league": numbered_list(
                lambda ns: set(tournament.leagues.filter(pk__in=ns).values_list("pk", flat=True)),
                "league_ids",
            ),
            "team": numbered_list(
                lambda ns: set(
                    Team.objects.filter(league__tournament=tournament, pk__in=ns).values_list(
                        "pk", flat=True
                    )
                ),
                "team_ids",
            ),
            "referee": numbered_list(
                lambda ns: set(tournament.referees.filter(pk__in=ns).values_list("pk", flat=True)),
                "referee_ids",
            ),
            "field": numbered_list(
                lambda ns: set(tournament.fields.filter(pk__in=ns).values_list("pk", flat=True)),
                "field_ids",
            ),
            "match": match_code,
            "source": choice(SOURCES),
            "event": choice((*ACTION_EVENTS, *EVENTS)),
            "cat": categories,
        }

    @classmethod
    def from_clean(cls, values: Mapping[str, str]) -> ActivityFilter:
        """Build from canonical strings (see ``cleaners``); nothing is checked again."""

        def number(name):
            return int(values[name]) if name in values else None

        def numbers(name):
            return tuple(int(t) for t in values[name].split(",")) if name in values else ()

        return cls(
            actor_id=number("who"),
            kind=number("what"),
            date_from=_date_or_none(values.get("from")),
            date_to=_date_or_none(values.get("to")),
            leagues=numbers("league"),
            teams=numbers("team"),
            referees=numbers("referee"),
            fields=numbers("field"),
            match=values.get("match"),
            source=values.get("source"),
            event=values.get("event"),
            categories=tuple(values["cat"].split(",")) if "cat" in values else (),
        )

    @classmethod
    def from_query(cls, query, tournament: Tournament) -> ActivityFilter:
        """Parse the GET names; anything invalid or foreign is dropped."""
        cleaners = cls.cleaners(tournament)
        values = {}
        for name, clean in cleaners.items():
            raw = (
                ",".join(query.getlist(name))
                if name in MULTI_FIELDS and hasattr(query, "getlist")
                else query.get(name)
            )
            if isinstance(raw, str) and raw.strip() and (cleaned := clean(raw.strip())):
                values[name] = cleaned
        return cls.from_clean(values)

    def query_params(self) -> dict[str, str]:
        """The active filters as querystring parameters (page links and the CSV link)."""
        params = {
            "who": self.actor_id,
            "what": self.kind,
            "from": self.date_from,
            "to": self.date_to,
            "league": ",".join(map(str, self.leagues)) or None,
            "team": ",".join(map(str, self.teams)) or None,
            "referee": ",".join(map(str, self.referees)) or None,
            "field": ",".join(map(str, self.fields)) or None,
            "match": self.match,
            "source": self.source,
            "event": self.event,
            "cat": ",".join(self.categories) or None,
        }
        return {key: str(value) for key, value in params.items() if value is not None}

    @property
    def category_ignored(self) -> bool:
        """Whether the categories are not applied: looking at a team, a referee or a game shows
        every line about it, whatever its category (#399, 2026-10-29)."""
        return bool(self.categories) and (
            bool(self.teams) or bool(self.referees) or self.match is not None
        )


def _midnight(day: datetime.date, tz, *, days_after: int = 0) -> datetime.datetime | None:
    """Start of ``day`` (+ ``days_after``) in ``tz`` as UTC; ``None`` (no bound) when that
    falls outside what ``datetime`` can hold, e.g. ``?to=9999-12-31``."""
    try:
        day += datetime.timedelta(days=days_after)
        return datetime.datetime.combine(day, datetime.time(), tz).astimezone(datetime.UTC)
    except OverflowError:
        return None


def activity_queryset(tournament: Tournament, flt: ActivityFilter) -> QuerySet[LogEntry]:
    qs = tournament_entries(tournament)
    if flt.actor_id is not None:
        qs = qs.filter(actor_id=flt.actor_id)
    if flt.kind is not None:
        qs = qs.filter(content_type_id=flt.kind)
    for key, picked in (
        ("league_ids", flt.leagues),
        ("team_ids", flt.teams),
        ("referee_ids", flt.referees),
        ("field_ids", flt.fields),
    ):
        if picked:  # any of the picked ones
            qs = qs.filter(reduce(or_, (involves_q(key, value) for value in picked)))
    if flt.match is not None:
        qs = qs.filter(additional_data__involves__match_code__iexact=flt.match)
    if flt.source is not None:
        qs = qs.filter(additional_data__source=flt.source)
    if flt.event in ACTION_EVENTS:
        qs = qs.filter(action=ACTION_EVENTS[flt.event])
    elif flt.event is not None:
        qs = qs.filter(additional_data__event=flt.event)
    if flt.categories and not flt.category_ignored:
        wanted = Q(additional_data__category__in=[c for c in flt.categories if c != IMPORTS])
        if IMPORTS in flt.categories:
            wanted = wanted | Q(additional_data__source="import")
        qs = qs.filter(wanted)
    tz = ZoneInfo(tournament.timezone)
    if flt.date_from is not None and (start := _midnight(flt.date_from, tz)) is not None:
        qs = qs.filter(timestamp__gte=start)
    if flt.date_to is not None and (end := _midnight(flt.date_to, tz, days_after=1)) is not None:
        qs = qs.filter(timestamp__lt=end)
    return qs.select_related("actor", "content_type").order_by("-timestamp", "-pk")


def who_label(entry: LogEntry) -> str:
    """The actor's email; if the account is gone, the email auditlog stored with the entry."""
    email = entry.actor.email if entry.actor is not None else entry.actor_email
    data = entry.additional_data or {}
    if portal := data.get("via_portal"):
        # The signed-in contact, or the staff member viewing as the team, is named too.
        team = portal.get("name") or f"team {portal.get('team')}"
        return f"{email} (team portal of {team})" if email else f"Team portal ({team})"
    if not email:
        return "System"
    via = data.get("via_token")
    if via:
        return f"Referee app link for {via['match']} (issued by {email})"
    return email


def change_rows(
    entry: LogEntry, fk_names: dict | None = None, *, tz: datetime.tzinfo
) -> list[tuple[str, str, str]]:
    """(field label, old, new) per changed field; times in ``tz``, unset values as ``BLANK``.

    auditlog resolves every foreign-key value with its own query. Pass one shared
    ``fk_names`` dict across entries to resolve each (model, pk) only once. An entry
    auditlog cannot display still gets rows, with its values as stored.
    """
    try:
        return _change_rows(_with_text_values(entry), fk_names, tz=tz)
    except Exception:
        # One malformed entry (another writer, a removed model) must not break the page.
        logger.warning("Activity: showing LogEntry %s raw", entry.pk, exc_info=True)
        return _raw_rows(entry)


def _display(entry: LogEntry, fk_names: dict | None, *, tz: datetime.tzinfo) -> dict:
    """auditlog's ``changes_display_dict`` (label -> values), FK names memoised in
    ``fk_names`` and datetimes in ``tz``."""
    if fk_names is not None:
        resolve = entry._get_changes_display_for_fk_field

        def cached(field, value):
            key = (field.related_model, value)
            if key not in fk_names:
                fk_names[key] = resolve(field, value)
            return fk_names[key]

        entry._get_changes_display_for_fk_field = cached
    display = entry.changes_display_dict
    # A masked value is no choice, so auditlog's choices lookup turns it into "None" and a
    # set value would read as blank; show what was stored ("[redacted]", "" or "None").
    model = entry.content_type.model_class()
    masked = auditlog.get_model_fields(model)["mask_fields"] if auditlog.contains(model) else []
    for field, label, values in _labelled_fields(entry):
        if field.name in masked and label in display and not _is_link(values):
            display[label] = list(values)
    # auditlog renders datetimes in settings.TIME_ZONE (UTC); redo them from the raw values.
    for label, values in _datetime_changes(entry):
        if label in display:
            display[label] = [_local_datetime(value, tz) for value in values]
    return display


def _change_rows(
    entry: LogEntry, fk_names: dict | None, *, tz: datetime.tzinfo
) -> list[tuple[str, str, str]]:
    display = _display(entry, fk_names, tz=tz)
    # Auto-updated timestamps move on every save and only bury the real change.
    for field, label, _ in _labelled_fields(entry):
        if getattr(field, "auto_now", False):
            display.pop(label, None)
    # Link (m2m) changes are stored as {"type", "operation", "objects"}, not as an old/new
    # pair, and changes_display_dict flattens that dict into its keys; read them raw.
    links = {label: values for _, label, values in _labelled_fields(entry) if _is_link(values)}
    raw = {label: values for _, label, values in _labelled_fields(entry)}
    # PostgreSQL's jsonb does not keep key order, so sort by model field order (fields the
    # model no longer has go last, by name) to show the same order on every database.
    model = entry.content_type.model_class()
    fields = list(model._meta.get_fields()) if model is not None else []
    position = {label: fields.index(field) for field, label, _ in _labelled_fields(entry)}
    display = dict(
        sorted(display.items(), key=lambda item: (position.get(item[0], len(fields)), item[0]))
    )
    rows = []
    for label, values in display.items():
        # A reverse-side add (``league.fields.add(field)``) is logged on the League under
        # the Field's ``leagues`` name, so no League field labels it; its value stays raw.
        link = links.get(label) or (values if _is_link(values) else None)
        if link is not None:
            verb = "added" if link.get("operation") == "add" else "removed"
            rows.append((label, BLANK, f"{verb} {', '.join(link.get('objects', []))}"))
        else:
            old, new = values
            stored = raw.get(label)
            rows.append(
                (label, _blank(_untruncated(old, stored, 0)), _blank(_untruncated(new, stored, 1)))
            )
    return rows


def _untruncated(shown: str, stored, side: int) -> str:
    """The stored text when auditlog cut ``shown`` for display (a long team answer): the old
    full text must stay readable, especially after a deadline. The Activity page folds long
    values (``activity/list.html``)."""
    if isinstance(shown, str) and shown.endswith("...") and isinstance(stored, list | tuple):
        full = stored[side] if len(stored) == 2 else None
        if isinstance(full, str) and full.startswith(shown[:-3]):
            return full
    return shown


def _is_link(values) -> bool:
    return isinstance(values, dict) and values.get("type") == "m2m"


def _with_text_values(entry: LogEntry) -> LogEntry:
    """``entry``, or a copy of it whose old/new values are text as auditlog writes them.

    Hand-written entries can hold ints, dicts or lists (``"version": [2, 3]``), which
    ``changes_display_dict`` cannot truncate; link changes are left as they are.
    """
    changes = entry.changes_dict
    text = {name: v if _is_link(v) else _text_pair(v) for name, v in changes.items()}
    if text == changes:
        return entry
    entry = copy.copy(entry)  # the caller's entry keeps what was stored
    entry.changes = text
    return entry


def _text_pair(values) -> list[str]:
    if isinstance(values, list | tuple) and len(values) == 2:
        return [_text(value) for value in values]
    return ["None", _text(values)]  # not an old/new pair: show it as the new value


def _text(value) -> str:
    """A stored value as text: ``{"1": "main"}`` reads ``1: main``, a list its items."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return ", ".join(f"{key}: {_text(item)}" for key, item in value.items())
    if isinstance(value, list | tuple):
        return ", ".join(_text(item) for item in value)
    return str(value)  # None reads "None", which shows as BLANK like auditlog's own


def _raw_rows(entry: LogEntry) -> list[tuple[str, str, str]]:
    changes = entry.changes_dict
    if not isinstance(changes, dict):
        return [("changes", BLANK, _blank(_text(changes)))]
    rows = []
    for name, values in changes.items():
        old, new = _text_pair(values)
        rows.append((str(name), _blank(old), _blank(new)))
    return rows


def snapshot_rows(
    entry: LogEntry, fk_names: dict | None = None, *, tz: datetime.tzinfo
) -> list[tuple[str, str]]:
    """(field label, value) for a created or deleted entry: the object's own values, in model
    field order, humanised like ``change_rows``.

    Leaves out what says nothing about the object: the primary key, auto timestamps, reverse
    relations (auditlog records them as e.g. ``core.StageEntry.None``), the tournament the
    page is already scoped to, and blank values.
    """
    side = 2 if entry.action == LogEntry.Action.CREATE else 1  # the value that exists
    fields = {label: field for field, label, _ in _labelled_fields(entry)}
    model = entry.content_type.model_class()
    order = {f: i for i, f in enumerate(model._meta.get_fields())} if model is not None else {}
    kept = []
    for row in change_rows(entry, fk_names, tz=tz):
        label, value = row[0], row[side]
        field = fields.get(label)
        if value in _EMPTY_VALUES or (field is not None and _says_nothing(field)):
            continue
        kept.append((order.get(field, len(order)), label, value))
    return [(label, value) for _, label, value in sorted(kept, key=lambda item: item[0])]


def _says_nothing(field) -> bool:
    if not field.concrete or field.primary_key:
        return True
    if getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
        return True
    return field.is_relation and field.related_model is Tournament


def _labelled_fields(entry: LogEntry):
    """(model field, display label, raw values) per field in the entry, labelled as
    auditlog labels it in ``changes_display_dict``; fields the model no longer has are skipped."""
    model = entry.content_type.model_class()
    if model is None:
        return
    for name, values in entry.changes_dict.items():
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            continue
        yield field, _label(model, field), values


def _label(model, field) -> str:
    mapping = auditlog.get_model_fields(model)["mapping_fields"] if auditlog.contains(model) else {}
    return mapping.get(field.name, getattr(field, "verbose_name", field.name))


def _labels(model) -> dict[str, str]:
    names = [*_names(model), *_link_names(model)]
    return {name: _label(model, model._meta.get_field(name)) for name in names}


def _datetime_changes(entry: LogEntry):
    """(display label, raw values) for each DateTimeField in the entry."""
    for field, label, values in _labelled_fields(entry):
        if getattr(field, "choices", None) or field.get_internal_type() != "DateTimeField":
            continue
        yield label, values


def _local_datetime(value, tz) -> str:
    try:
        moment = datetime.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return value  # "None", blank, or not a timestamp: shown as stored
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    return dateformat.format(moment.astimezone(tz), DATETIME_FORMAT)


def _blank(value):
    return BLANK if value is None or value in ("None", "") else value


@dataclass(frozen=True)
class RecordState:
    """The record on one side of an entry: ``(label, value, changed)`` per audited field, in
    model field order, then the many-to-many fields as the full membership. ``value`` is
    ``None`` where the log cannot account for the field, or where it is over
    ``RECORD_VALUE_LIMIT`` characters. ``reconstructed``: some values come from the object's
    other entries, not this one (a membership always does, and does not count)."""

    rows: list[tuple[str, str | None, bool]]
    reconstructed: bool

    def text(self) -> str:
        """``field: value; ...`` for the CSV."""
        values = "; ".join(f"{label}: {UNKNOWN if v is None else v}" for label, v, _ in self.rows)
        return f"(reconstructed) {values}" if self.reconstructed else values


#: How a field the log cannot account for reads.
UNKNOWN = "unknown"


def record_states(
    entries: Iterable[LogEntry], fk_names: dict | None = None, *, tz: datetime.tzinfo
) -> dict[int, tuple[RecordState | None, RecordState | None]]:
    """``entry.pk -> (before, after)``: the whole audited record around each entry.

    A create has no before and a delete no after; both record every field. So does an
    update that stores the record's other fields (``unchanged``, see ``core.activity.audit``). For
    an older update the rest is replayed from the object's other entries, forward from its
    create and backward from the row as it is now; a field neither direction accounts for,
    or on which they disagree, is unknown, and so is any value over ``RECORD_VALUE_LIMIT``
    characters, however the entry is read. A many-to-many field's membership is always replayed
    from the object's link entries (forward from its create, backward from the current
    members); a change made on the other side of the relation is not in them, so the two
    directions then disagree and the membership reads unknown, as it does before a removal
    that does not list exactly the members removed (``_link_deltas``). Queries: one for the
    histories, one per model for the current rows and one per model the foreign keys point at (plus one per nullable
    foreign key of that model), however many entries.
    """
    sides = {}
    incomplete = defaultdict(set)  # model -> object pks whose history is replayed
    for entry in entries:
        model = entry.content_type.model_class()
        if model is None or not _names(model):
            continue
        side = _Sides(entry, model, *_recorded(entry, model))
        sides[entry.pk] = side
        if side.incomplete():
            incomplete[model].add(entry.object_pk)
    replays = _replay_all(incomplete)
    for side in sides.values():
        if side.incomplete():
            replay = replays.get((side.model, side.entry.object_pk))
            side.fill(*(replay[side.entry.pk] if replay else ({}, {}, {}, {})))
    if fk_names is not None:
        _prefetch_fk_names(sides.values(), fk_names)
    return {pk: side.render(fk_names, tz=tz) for pk, side in sides.items()}


def _link_names(model) -> list[str]:
    """The audited many-to-many fields, in model order; their entries hold a delta, not a
    value, so the page replays their membership."""
    if not auditlog.contains(model):
        return []
    # auditlog's public ``get_model_fields`` leaves the m2m list out.
    wanted = auditlog._registry[model]["m2m_fields"]
    return [f.name for f in model._meta.many_to_many if f.name in wanted]


def _members(names: Iterable[str]) -> str:
    return ", ".join(sorted(names)) or "None"


def _link_deltas(entry: LogEntry, model) -> dict[str, tuple[bool, frozenset[str], bool]]:
    """``field -> (added?, member names, exact?)`` for each many-to-many change in the entry.

    An add is exact (Django logs only the rows it inserts). A removal is exact only when the
    entry says so (``core.activity.audit.LINKS_EXACT``): auditlog's own receiver logs a ``clear()`` as
    removing every row of the target model, and a ``remove()`` of a non-member as removed.
    Such a removal still leaves the right members after it, but not before it."""
    links = set(_link_names(model))
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    deltas = {}
    raw = entry.changes_dict if isinstance(entry.changes_dict, dict) else {}
    for key, values in raw.items():
        name = field_name(model, key)
        if name in links and _is_link(values) and isinstance(values.get("objects"), list):
            objects = frozenset(smart_str(o) for o in values["objects"])
            added = values.get("operation") == "add"
            deltas[name] = (added, objects, added or data.get(LINKS_EXACT) is True)
    return deltas


def _names(model) -> list[str]:
    """The audited fields the Before / After columns show, in model order; like the Change
    column, they leave out auto-updated timestamps."""
    return [
        f.name
        for f in audited_fields(model)
        if not f.primary_key and not getattr(f, "auto_now", False)
    ]


@dataclass
class _Sides:
    entry: LogEntry
    model: type
    before: dict | None  # field -> stored value; an unknown field is left out
    after: dict | None
    changed: set[str]
    reconstructed: bool = False

    def _missing_fields(self) -> bool:
        """An update that does not record every field on both sides."""
        if self.before is None or self.after is None:
            return False
        names = set(_names(self.model))
        return not (names <= self.before.keys() and names <= self.after.keys())

    def incomplete(self) -> bool:
        """Whether the replay has something to add: fields an update does not record, or the
        membership of a many-to-many field (never recorded)."""
        return self._missing_fields() or (self.before is not None and bool(_link_names(self.model)))

    def fill(self, fwd_before, fwd_after, bwd_before, bwd_after):
        """Take the fields this entry does not record from the replay, where it agrees."""
        rebuild = self._missing_fields()
        links = set(_link_names(self.model))

        def pick(values):
            return values if rebuild else {k: v for k, v in values.items() if k in links}

        if self.before is not None:
            self.before = _merge(self.before, pick(fwd_before), pick(bwd_before))
        if self.after is not None:
            self.after = _merge(self.after, pick(fwd_after), pick(bwd_after))
        self.reconstructed = rebuild

    def render(self, fk_names, *, tz) -> tuple[RecordState | None, RecordState | None]:
        before, after = self.before or {}, self.after or {}
        names = _names(self.model)
        links = _link_names(self.model)
        pairs = {
            name: [before.get(name) or "None", after.get(name) or "None"]
            for name in names
            if name in before or name in after
        }
        try:
            values = _display_by_name(self.entry, pairs, fk_names, tz=tz)
        except Exception:
            # One malformed entry (another writer, a removed model) must not break the page.
            logger.warning(
                "Activity: showing LogEntry %s's record raw", self.entry.pk, exc_info=True
            )
            values = {name: (_blank(old), _blank(new)) for name, (old, new) in pairs.items()}
        labels = _labels(self.model)

        def side(state, index):
            if state is None:
                return None
            rows = [
                (
                    labels.get(name, name),
                    values[name][index] if state.get(name) is not None else None,
                    name in self.changed,
                )
                for name in names
            ]
            for name in links:
                members = state.get(name)
                rows.append(
                    (
                        labels.get(name, name),
                        None if members is None else _blank(_members(members)),
                        name in self.changed,
                    )
                )
            return RecordState(rows=rows, reconstructed=self.reconstructed)

        return side(self.before, 0), side(self.after, 1)


def _recorded(entry: LogEntry, model) -> tuple[dict | None, dict | None, set[str]]:
    """``(before, after, changed fields)`` as the entry itself records them; nothing for an
    entry too malformed to read (a replay then starts afresh after it, as after a delete)."""
    try:
        return _read_recorded(entry, model)
    except Exception:
        logger.warning("Activity: cannot read LogEntry %s's record", entry.pk, exc_info=True)
        return None, None, set()


def _read_recorded(entry: LogEntry, model) -> tuple[dict | None, dict | None, set[str]]:
    names = _names(model)
    links = _link_names(model)
    raw = entry.changes_dict if isinstance(entry.changes_dict, dict) else {}
    changes = {}
    for key, values in raw.items():
        name = field_name(model, key)
        if name in names and not _is_link(values):
            changes[name] = [_bounded(_canonical(model, name, v)) for v in _text_pair(values)]
    changed_links = set(_link_deltas(entry, model))
    if entry.action in (LogEntry.Action.CREATE, LogEntry.Action.DELETE):
        index = 1 if entry.action == LogEntry.Action.CREATE else 0
        # auditlog leaves out the fields that are None, so a missing field is blank if it
        # can be; a missing NOT NULL field means the entry is incomplete: unknown.
        values = {}
        for name in names:
            if name in changes:
                values[name] = changes[name][index]
            elif model._meta.get_field(name).null:
                values[name] = "None"
        if index:
            # A new row has no members yet (a form adds them after the save, as link entries).
            values.update({name: frozenset() for name in links})
        return (None, values, set()) if index else (values, None, set())
    if entry.action != LogEntry.Action.UPDATE:
        return None, None, set()
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    unchanged = data.get("unchanged")
    base = {}
    for key, value in (unchanged if isinstance(unchanged, dict) else {}).items():
        name = field_name(model, key)
        if name in names and isinstance(value, str):
            base[name] = _bounded(_canonical(model, name, value))
    before = {**base, **{name: old for name, (old, _) in changes.items()}}
    after = {**base, **{name: new for name, (_, new) in changes.items()}}
    return before, after, set(changes) | changed_links


def _bounded(value: str) -> str | None:
    """``None`` (unknown) for a value over ``RECORD_VALUE_LIMIT``: the page never repeats a
    long text in every row, whether the entry stores it or a replay finds it."""
    return None if len(value) > RECORD_VALUE_LIMIT else value


def _canonical(model, name, value: str) -> str:
    """A datetime as auditlog writes it (naive UTC), whoever wrote the entry."""
    if model._meta.get_field(name).get_internal_type() != "DateTimeField":
        return value
    try:
        moment = datetime.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return value
    if moment.tzinfo is not None:
        moment = moment.astimezone(datetime.UTC).replace(tzinfo=None)
    return str(moment)


def _replay_all(incomplete: dict) -> dict:
    """``(model, object_pk) -> {entry.pk: (fwd_before, fwd_after, bwd_before, bwd_after)}``."""
    if not incomplete:
        return {}
    query, models = Q(), {}
    for model, pks in incomplete.items():
        content_type = ContentType.objects.get_for_model(model)
        models[content_type.pk] = model
        query |= Q(content_type_id=content_type.pk, object_pk__in=pks)
    histories = defaultdict(list)
    for entry in (
        LogEntry.objects.filter(query)
        .only(
            "action", "object_pk", "content_type_id", "changes", "changes_text", "additional_data"
        )
        .order_by("timestamp", "pk")
    ):
        histories[(models[entry.content_type_id], entry.object_pk)].append(entry)
    current = {}
    for model, pks in incomplete.items():
        ids = []
        for pk in pks:
            try:
                ids.append(model._meta.pk.to_python(pk))
            except ValidationError:
                continue
        links = _link_names(model)
        rows = model._base_manager.filter(pk__in=ids).prefetch_related(*links)
        for obj in rows:
            state = {
                name: _bounded(_canonical(model, name, value))
                for name, value in record_state(obj, limit=None).items()
            }
            for name in links:
                state[name] = frozenset(smart_str(m) for m in getattr(obj, name).all())
            current[(model, str(obj.pk))] = state
    return {key: _replay(history, key[0], current.get(key)) for key, history in histories.items()}


def _replay(history: list[LogEntry], model, current: dict | None) -> dict:
    """Each entry's sides as the entries before it (forward) and after it plus the current
    row (backward) leave them."""
    recorded = []
    for entry in history:
        before, after = _recorded(entry, model)[:2]
        recorded.append((entry.pk, *_with_omissions(entry, model, before, after)))
        deltas = _link_deltas(entry, model)
        recorded[-1] += (deltas,)
    forward, state = {}, {}
    for pk, before, after, deltas in recorded:
        state = {} if before is None else {**state, **before}
        state_before = state
        state = {} if after is None else {**state, **after}
        state = _apply(state, deltas)
        forward[pk] = (state_before, state)
    backward, state = {}, dict(current or {})
    for pk, before, after, deltas in reversed(recorded):
        state = {} if after is None else {**state, **after}
        state_after = state
        state = _apply(state, deltas, undo=True)
        state = {} if before is None else {**state, **before}
        backward[pk] = (state, state_after)
    return {pk: (*forward[pk], *backward[pk]) for pk, *_ in recorded}


def _apply(state: dict, deltas: dict, *, undo: bool = False) -> dict:
    """``state`` after the link changes (or before them, with ``undo``). Undoing a removal
    that is not exact leaves the membership unknown: it may list rows that were never in."""
    for name, (added, objects, exact) in deltas.items():
        if state.get(name) is None:
            continue
        if undo and not exact:
            state = {**state, name: None}
            continue
        members = state[name]
        state = {**state, name: members | objects if added != undo else members - objects}
    return state


def _with_omissions(entry: LogEntry, model, before, after):
    """An update that stores its record leaves out a field it cannot hold (too long): that
    field is unknown there, not what an earlier entry left it as."""
    data = entry.additional_data
    if before is None or after is None or not isinstance(data, dict) or "unchanged" not in data:
        return before, after
    omitted = {name: None for name in _names(model) if name not in before}
    return {**omitted, **before}, {**omitted, **after}


_MISSING = object()


def _merge(recorded: dict, forward: dict, backward: dict) -> dict:
    """The entry's own values, plus each other field where the replays that know it agree."""
    merged = dict(recorded)
    for name in forward.keys() | backward.keys():
        if name in merged:
            continue
        ahead, behind = forward.get(name, _MISSING), backward.get(name, _MISSING)
        if ahead is _MISSING or behind is _MISSING or ahead == behind:
            merged[name] = behind if ahead is _MISSING else ahead
    return merged


def _prefetch_fk_names(sides: Iterable[_Sides], fk_names: dict) -> None:
    """Fill ``fk_names`` (as ``change_rows`` reads it) with one query per related model,
    plus one per nullable foreign key of it."""
    wanted = defaultdict(set)
    for side in sides:
        relations = {f.name: f for f in audited_fields(side.model) if f.is_relation}
        for values in (side.before or {}, side.after or {}):
            for name, value in values.items():
                field = relations.get(name)
                key = (field.related_model, value) if field is not None else None
                if key is not None and value != "None" and key not in fk_names:
                    wanted[field.related_model].add(value)
    for related, values in wanted.items():
        pks = {}
        for value in values:
            try:
                pks[value] = related._meta.pk.to_python(value)
            except ValidationError:
                continue  # auditlog shows such a value as stored
        # select_related(): most __str__ methods name a parent (a stage's league, ...). It
        # skips nullable foreign keys, so those come in one prefetch each (a volunteer
        # role's league) rather than one query per object.
        nullable = [
            Prefetch(f.name, queryset=_get_manager_from_settings(f.related_model).select_related())
            for f in related._meta.concrete_fields
            if f.many_to_one and f.null
        ]
        manager = _get_manager_from_settings(related)
        found = manager.select_related().prefetch_related(*nullable).in_bulk(list(pks.values()))
        for value, pk in pks.items():
            obj = found.get(pk)
            fk_names[(related, value)] = (
                smart_str(obj) if obj is not None else f"Deleted '{related.__name__}' ({value})"
            )


def _display_by_name(entry, pairs, fk_names, *, tz) -> dict:
    """``name -> (old, new)`` as the Change column shows ``pairs``."""
    synthetic = copy.copy(entry)  # the caller's entry keeps what was stored
    synthetic.changes, synthetic.changes_text = pairs, ""
    display = _display(synthetic, fk_names, tz=tz) if pairs else {}
    values = {}
    for field, label, raw in _labelled_fields(synthetic):
        old, new = display.get(label, raw)
        values[field.name] = (_blank(old), _blank(new))
    return values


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
        cache.set(key, names, UNINDEXED_CACHE_SECONDS)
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
        "categories": list(CATEGORY_CHOICES),
    }
