"""Query, filter and render helpers behind the host Activity page and its CSV. The whole
record around an entry is reconstructed in ``core.activity.record_states``."""

import copy
import datetime
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import reduce
from operator import or_
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist
from django.db import connection
from django.db.models import BooleanField, Q, QuerySet
from django.db.models.expressions import RawSQL
from django.utils.formats import date_format
from django.utils.translation import gettext, gettext_lazy, gettext_noop, pgettext, pgettext_lazy

from core.activity.kinds import kind_name
from core.activity.tags import ACCESS, EVENTS, GAMEPLAY, ID_KEYS, SETUP, SOURCES
from core.i18n.content import LEVEL
from core.i18n.marks import pgettext_noop
from core.models import Team, Tournament

logger = logging.getLogger(__name__)

#: action -> (label, pill class)
ACTIONS = {
    LogEntry.Action.CREATE: (pgettext_lazy("activity", "created"), "ok"),
    LogEntry.Action.UPDATE: (pgettext_lazy("activity", "updated"), "mute"),
    LogEntry.Action.DELETE: (pgettext_lazy("activity", "deleted"), "warn"),
}

#: How an unset value (``None``, stored as ``"None"``, or blank) reads in a diff.
BLANK = "—"
#: How many of a created object's values the Change column shows.
SUMMARY_FIELDS = 3
#: Values that say nothing about a created / deleted object (empty JSON included).
_EMPTY_VALUES = frozenset({BLANK, "{}", "[]", "null"})
#: The generator records the queue date, not the outcome of delivery.
DIGEST_LABEL = gettext_lazy("Daily approval digest queued")
_TOURNAMENT_AUTO = frozenset(
    field.name for field in Tournament._meta.concrete_fields if getattr(field, "auto_now", False)
)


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
    (GAMEPLAY, gettext_lazy("Gameplay")),
    (SETUP, gettext_lazy("Setup")),
    (ACCESS, gettext_lazy("Permissions")),
    (IMPORTS, gettext_lazy("Imports")),
)
CATEGORY_LABELS = dict(CATEGORY_CHOICES)
#: ``event=`` also takes the action columns.
ACTION_EVENTS = {
    "created": LogEntry.Action.CREATE,
    "updated": LogEntry.Action.UPDATE,
    "deleted": LogEntry.Action.DELETE,
}
SOURCE_LABELS = {
    "web": gettext_lazy("Web"),
    "referee_app": gettext_lazy("Referee app"),
    "import": gettext_lazy("Import"),
    "cli": gettext_lazy("Command line"),
    "portal": gettext_lazy("Portal link"),
    "ical": gettext_lazy("Calendar feed"),
    "system": gettext_lazy("System"),
}
#: The events as ``event_label`` words them.
EVENT_LABELS = (
    pgettext_noop("activity", "Created"),
    pgettext_noop("activity", "Updated"),
    pgettext_noop("activity", "Deleted"),
    pgettext_noop("activity", "Result entered"),
    pgettext_noop("activity", "Result corrected"),
    pgettext_noop("activity", "Match reopen"),
    pgettext_noop("activity", "Rescheduled"),
    pgettext_noop("activity", "Cancelled"),
    pgettext_noop("activity", "Forfeited"),
    pgettext_noop("activity", "Referee assigned"),
    pgettext_noop("activity", "Referee removed"),
    pgettext_noop("activity", "Archived"),
    pgettext_noop("activity", "Unarchived"),
    pgettext_noop("activity", "Host added"),
    pgettext_noop("activity", "Host removed"),
    pgettext_noop("activity", "Role granted"),
    pgettext_noop("activity", "Role revoked"),
    pgettext_noop("activity", "Link issued"),
    pgettext_noop("activity", "Link revoked"),
)
#: What a row can be removed with, as its entry says (``removed_with_label``).
REMOVED_WITH = (
    gettext_noop("removed with the team"),
    gettext_noop("removed with the robot"),
    gettext_noop("removed with the match"),
    gettext_noop("removed with the run"),
)
UNINDEXED_CACHE_SECONDS = 60
_MATCH_CODE = re.compile(r"^[^\x00-\x1f\x7f]{1,40}$")


def event_label(event: str) -> str:
    """``result_entered`` is "Result entered", in the reader's language."""
    label = event.replace("_", " ").capitalize()
    return pgettext("activity", label)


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
        team = portal.get("name") or gettext("team %(number)s") % {"number": portal.get("team")}
        if email:
            return gettext("%(email)s (team portal of %(team)s)") % {"email": email, "team": team}
        return gettext("Team portal (%(team)s)") % {"team": team}
    if not email:
        return gettext("System")
    via = data.get("via_token")
    if via:
        text = gettext("Referee app link for %(match)s (issued by %(email)s)")
        return text % {"match": via["match"], "email": email}
    return email


def is_digest_entry(entry: LogEntry) -> bool:
    """Whether ``entry`` is a :data:`DIGEST_LABEL` entry: an update of its tournament that
    changes ``pending_digest_sent_on`` and, apart from auto timestamps, nothing else."""
    if entry.action != LogEntry.Action.UPDATE or entry.content_type.model_class() is not Tournament:
        return False
    changes = entry.changes_dict
    return isinstance(changes, dict) and set(changes) - _TOURNAMENT_AUTO == {
        "pending_digest_sent_on"
    }


def removed_with_label(entry: LogEntry) -> str:
    """ "removed with the robot" (team, match, run) for a row deleted along with that parent,
    as its entry's ``removed_with`` marker says (inspection/removal.py); "" otherwise."""
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    kind = data.get("removed_with")
    if not isinstance(kind, str) or not kind:
        return ""
    label = f"removed with the {kind}"
    return gettext(label)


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
    # A daily hour has no zone: drop the blank TIME_FORMAT leaves in its place.
    for field, label, _ in _labelled_fields(entry):
        if field.get_internal_type() == "TimeField" and label in display:  # not translated
            display[label] = [value.rstrip() for value in display[label]]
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
    translated = {
        label for field, label, _ in _labelled_fields(entry) if field.name == "translations"
    }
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
            text = (
                gettext("added %(names)s")
                if link.get("operation") == "add"
                else gettext("removed %(names)s")
            )
            rows.append((label, BLANK, text % {"names": ", ".join(link.get("objects", []))}))
        elif label in translated:
            rows += _translation_rows(raw[label])
        else:
            old, new = values
            stored = raw.get(label)
            rows.append(
                (label, _blank(_untruncated(old, stored, 0)), _blank(_untruncated(new, stored, 1)))
            )
    return rows


def _translation_rows(stored) -> list[tuple[str, str, str]]:
    """A row for each changed text of ``core.i18n.content``, stored as JSON: "Deutsch (Du): name"."""
    sides = [_parsed(value) for value in stored]
    names = dict(settings.LANGUAGES)
    rows = []
    for language in sorted({*sides[0], *sides[1]}):
        before, after = (side.get(language, {}) for side in sides)
        for field in sorted({*before, *after}):
            old, new = before.get(field), after.get(field)
            if old == new:
                continue
            old_text, new_text = (_blank(entry["text"] if entry else "") for entry in (old, new))
            if old_text == new_text:
                new_text = gettext("still fits the changed text")
            name = field
            if field.startswith(LEVEL):
                name = gettext("level %(level)s") % {"level": field.removeprefix(LEVEL)}
            rows.append((f"{names.get(language, language)}: {name}", old_text, new_text))
    return rows


def _parsed(value: str) -> dict:
    try:
        found = json.loads(value)
    except ValueError:  # "None": the row was not there yet
        return {}
    return found if isinstance(found, dict) else {}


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
    # Not an old/new pair: show it as the new value.
    return ["None", _text(values)]  # not translated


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
        return [(gettext("changes"), BLANK, _blank(_text(changes)))]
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


def _datetime_changes(entry: LogEntry):
    """(display label, raw values) for each DateTimeField in the entry."""
    for field, label, values in _labelled_fields(entry):
        is_moment = field.get_internal_type() == "DateTimeField"  # not translated
        if getattr(field, "choices", None) or not is_moment:
            continue
        yield label, values


def _local_datetime(value, tz) -> str:
    try:
        moment = datetime.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return value  # "None", blank, or not a timestamp: shown as stored
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    return date_format(moment.astimezone(tz), pgettext("date format", "D j M H:i T"))


def _blank(value):
    return BLANK if value is None or value in ("None", "") else value  # not translated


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
        "kinds": sorted(((kind.pk, kind_name(kind)) for kind in kinds), key=lambda pair: pair[1]),
        "leagues": list(tournament.leagues.order_by("order", "abbrev")),
        "teams": list(teams.items()),
        "referees": list(
            tournament.referees.select_related("person").order_by(
                "person__last_name", "person__first_name", "pk"
            )
        ),
        "fields": list(tournament.fields.order_by("name", "pk")),
        "events": [(e, event_label(e)) for e in EVENTS if e in named],
        "actions": [(name, event_label(name)) for name in ACTION_EVENTS],
        "sources": list(SOURCE_LABELS.items()),
        "categories": list(CATEGORY_CHOICES),
    }
