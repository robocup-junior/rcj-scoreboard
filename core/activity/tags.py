"""Write-time tags on tournament audit entries.

Every tournament entry gets, next to its ``tournament_id``:

- ``involves``: the leagues, teams, referees and fields it is about, and its match (id and
  code), read from the object when the entry is written;
- ``category``: gameplay, setup or access;
- ``event``: a named event when the rules below recognise one (``result_entered``...);
- ``source``: where the write came from (web, referee app, import, command line...);
- ``tag_v``: the version of these rules. A backfill re-tags entries below ``TAG_VERSION``.

The Activity page filters on these keys, so entries about deleted objects still filter.

What a model involves follows from its foreign keys (``_derived``); a registration passes a
``Tags`` for what they do not say. Both are paths from a row to the ids it involves. A path is
Django-style (``stage__league_id``); a hop through a reverse or many-to-many relation
(``match_referees__referee_id``) yields a list. ``involvement`` is a pure function of the
values found at those paths, and ``classify`` and ``source_of`` are pure functions of an
entry's own data, so a backfill can feed them recorded values instead of live rows.

Kept free of ``core.activity.audit`` imports: ``core.activity.audit`` stamps the tags.
"""

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import cache
from typing import Any

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Manager, Model, prefetch_related_objects
from django.utils.module_loading import import_string

#: Bump when a rule below changes; older entries are then re-tagged by the backfill.
TAG_VERSION = 2

GAMEPLAY, SETUP, ACCESS = "gameplay", "setup", "access"
#: The context of an action, for the models whose category depends on it (``Tags.contextual``).
CONTEXTS = (GAMEPLAY, SETUP)

#: Where a write came from. A marker may name one; otherwise ``source_of`` derives it.
#: ``portal`` marks writes made through the team portal.
SOURCES = ("web", "referee_app", "import", "cli", "portal", "system", "ical")

#: Named events. A marker may name one (``match_reopen`` does); otherwise ``classify``
#: derives it from the entry's changes.
EVENTS = (
    "result_entered",
    "result_corrected",
    "match_reopen",
    "rescheduled",
    "cancelled",
    "forfeited",
    "referee_assigned",
    "referee_removed",
    "archived",
    "unarchived",
    "host_added",
    "host_removed",
    "role_granted",
    "role_revoked",
    "link_issued",
    "link_revoked",
)
#: Events that make an entry an access entry, whatever its model's category.
ACCESS_EVENTS = frozenset(
    {
        "archived",
        "unarchived",
        "host_added",
        "host_removed",
        "role_granted",
        "role_revoked",
        "link_issued",
        "link_revoked",
    }
)

#: The keys of ``involves``. Id lists are sorted and never empty; an empty one is left out.
ID_KEYS = ("league_ids", "team_ids", "referee_ids", "field_ids")
MATCH_ID, MATCH_CODE = "match_id", "match_code"
#: Events that are result lines; they carry their submitter.
RESULT_EVENTS = frozenset({"result_entered", "result_corrected"})

# auditlog's ``LogEntry.Action`` values, repeated so this module stays import-light.
CREATE, UPDATE, DELETE = 0, 1, 2


@dataclass(frozen=True)
class Tags:
    """How one model's entries are tagged, passed where the model is registered.

    Each id field lists paths from the row to ids of that kind; one left out (``None``) is
    derived from the model's foreign keys (``_derived``), and ``()`` says "none" on purpose. A
    path that starts at a list of the row itself (``leagues__id``) is read only for update
    entries: it costs a query, a fresh row has nothing there yet, and a deleted one logs its
    own children. The members a many-to-many entry adds or removes join such a path's ids (a
    field's removed league is still involved).

    ``contextual`` models take their category from the entry's
    ``context`` marker (``gameplay`` or ``setup``) when it has one, else ``category``.
    ``write_context`` names a function (``module.path:name``) that derives ``context`` and
    ``context_match`` (the match an action happened during) from the row at write time; an
    explicit ``audit_context`` marker wins over it. ``replaced`` maps a foreign key whose OLD
    value stays involved ("robot" -> the robot a module was taken from) to the model it
    points at and the id keys to read there, so a detach still shows for the old team.
    """

    category: str = SETUP
    leagues: tuple[str, ...] | None = None
    teams: tuple[str, ...] | None = None
    referees: tuple[str, ...] | None = None
    fields: tuple[str, ...] | None = None
    match: str | None = None
    match_code: str | None = None
    contextual: bool = False
    write_context: str | None = None
    replaced: Mapping[str, tuple[str, Mapping[str, str]]] = field(default_factory=dict)
    #: The row's own to-many relations (``leagues``, ``match_referees``), set by ``tags_for``.
    lists: frozenset[str] = frozenset()

    def by_key(self) -> dict[str, tuple[str, ...]]:
        return {
            "league_ids": self.leagues,
            "team_ids": self.teams,
            "referee_ids": self.referees,
            "field_ids": self.fields,
        }

    def paths(self, action: int) -> list[str]:
        """Every path ``involvement`` reads for an entry of ``action``, in a stable order."""
        found = [p for paths in self.by_key().values() for p in paths]
        found += [p for p in (self.match, self.match_code) if p]
        if action != UPDATE:
            found = [p for p in found if p.split("__")[0] not in self.lists]
        return list(dict.fromkeys(found))


#: Model label -> its scope path (``core.activity.audit.audit_scope``) and declared tags.
_DECLARED: dict[str, tuple[str, Tags]] = {}

#: The models whose ids an entry involves, and the ``Tags`` field that lists them.
_INVOLVED = {
    "core.League": "leagues",
    "core.Team": "teams",
    "soccer.Referee": "referees",
    "core.Field": "fields",
}


def declare_tags(model: type[Model], scope: str, tags: Tags) -> None:
    _DECLARED[model._meta.label] = (scope, tags)


@cache
def tags_for(label: str) -> Tags | None:
    """The tags of the ``label`` model; ``None`` when it is not audited in a tournament.

    Asked for after the app registry is ready: a derived path follows foreign keys."""
    if label not in _DECLARED:
        return None
    scope, declared = _DECLARED[label]
    model = apps.get_model(label)
    derived = {
        name: paths
        for name, paths in _derived(model, scope).items()
        if getattr(declared, name) is None
    }
    lists = {f.name for f in model._meta.get_fields() if f.one_to_many or f.many_to_many}
    return replace(declared, **derived, lists=frozenset(lists))


def _derived(model: type[Model], scope: str) -> dict[str, tuple[str, ...]]:
    """The leagues, teams, referees and fields ``model``'s foreign keys lead to: the row
    itself, those on the ``scope`` path to its tournament, and those it points at. A row with
    a team and no league of its own takes the team's league."""
    found: dict[str, dict[str, None]] = {name: {} for name in _INVOLVED.values()}

    def add(target, path):
        if name := _INVOLVED.get(target._meta.label):
            found[name][path] = None

    add(model, "pk")
    target, hops = model, () if scope == "self" else scope.split("__")
    for depth, hop in enumerate(hops, 1):
        target = target._meta.get_field(hop).related_model
        add(target, "__".join(hops[:depth]) + "_id")
    for key in model._meta.concrete_fields:
        if key.is_relation:
            add(key.related_model, key.attname)
    leagues = found["leagues"] or [
        f"{team.removesuffix('_id')}__league_id" for team in found["teams"]
    ]
    return {**{name: tuple(paths) for name, paths in found.items()}, "leagues": tuple(leagues)}


# --- Reading values from a live row (write time) ---------------------------------------


def read_path(obj: Model, path: str) -> Any:
    """The value at ``path`` from ``obj``, following the relations the row has cached.

    A hop through a related manager returns a list: from a prefetch when there is one, else
    from one ``values_list`` query. A hop to a row that no longer exists reads as ``None``.
    """
    head, _, rest = path.partition("__")
    try:
        target = getattr(obj, head)
    except ObjectDoesNotExist:
        return None
    if not rest or target is None:
        return target
    if isinstance(target, Manager):
        if _prefetched(obj, head):
            return [value for row in target.all() for value in _flat(read_path(row, rest))]
        if obj.pk is None:
            return []
        return list(target.values_list(rest, flat=True))
    return read_path(target, rest)


def involves_of(obj: Model, action: int) -> dict | None:
    """``obj``'s ``involves`` for an entry of ``action``; ``None`` for an untagged model."""
    tags = tags_for(obj._meta.label)
    if tags is None:
        return None
    return involvement(tags, {path: read_path(obj, path) for path in tags.paths(action)})


@contextmanager
def prefetched_tags(objs: list[Model], action: int):
    """For a batch of rows of one model, prefetch the related lists their tags read for
    ``action`` (one query, not one per row), and drop those caches again afterwards: a
    caller's later ``match.match_referees.all()`` must not read a stale list."""
    models = {type(obj) for obj in objs}
    tags = tags_for(objs[0]._meta.label) if len(objs) > 1 and len(models) == 1 else None
    heads = dict.fromkeys(path.split("__")[0] for path in tags.paths(action)) if tags else ()
    names = [
        head
        for head in heads
        if head in tags.lists and not all(_prefetched(obj, head) for obj in objs)
    ]
    # Only the rows this call prefetches for are cleaned up again: a caller's own prefetch
    # on some rows stays.
    fresh = [(obj, name) for name in names for obj in objs if not _prefetched(obj, name)]
    if names:
        prefetch_related_objects(objs, *names)
    try:
        yield
    finally:
        for obj, name in fresh:
            obj._prefetched_objects_cache.pop(name, None)


def _prefetched(obj: Model, name: str) -> bool:
    return name in getattr(obj, "_prefetched_objects_cache", {})


def link_involves(obj: Model, field_name: str, pks: Iterable, involves: dict) -> dict:
    """``involves`` for a many-to-many entry on ``obj.<field_name>`` changing ``pks``."""
    joined = tags_for(obj._meta.label).by_key().items()
    return merge_involves(
        involves, {key: _ids(pks) for key, paths in joined if f"{field_name}__id" in paths}
    )


# --- Pure rules (shared with the backfill) ---------------------------------------------


def _flat(value) -> list:
    if value is None:
        return []
    if isinstance(value, list | tuple | set | frozenset):
        return list(value)
    return [value]


def _ids(values: Iterable) -> list[int]:
    found = set()
    for value in values:
        try:
            number = int(value)
        except TypeError, ValueError:
            continue  # None, "None" or "" as auditlog records an unset key
        if number > 0:
            found.add(number)
    return sorted(found)


def involvement(tags: Tags, values: Mapping[str, Any]) -> dict:
    """``involves`` from ``values`` (path -> value or list of values) for a ``tags`` model.

    Ids may come as ints or as auditlog's strings; unset ones are skipped.
    """
    out: dict[str, Any] = {}
    for key, paths in tags.by_key().items():
        if ids := _ids(v for path in paths for v in _flat(values.get(path))):
            out[key] = ids
    if tags.match and (match_ids := _ids(_flat(values.get(tags.match)))):
        out[MATCH_ID] = match_ids[0]
    if tags.match_code:
        code = values.get(tags.match_code)
        if code not in (None, "", "None"):
            out[MATCH_CODE] = str(code)
    return out


# Match statuses, as ``soccer.models.Match.Status`` stores them (checked by a test).
SCHEDULED, COMPLETED, CANCELLED = "scheduled", "completed", "cancelled"
FORFEIT_STATUSES = frozenset({"forfeited", "withdrawn_forfeit"})
REPORTED_STATUSES = frozenset({COMPLETED}) | FORFEIT_STATUSES
RESULT_FIELDS = ("home_goals", "away_goals", "home_points", "away_points")


def _match_event(action: int, changes: Mapping, state: Mapping) -> str | None:
    if action != UPDATE:
        return None
    old, new = (changes["status"] if "status" in changes else [state.get("status")] * 2)[:2]
    if old != new:
        if new == CANCELLED:
            return "cancelled"
        if new in FORFEIT_STATUSES:
            return "forfeited"
        if old == SCHEDULED and new == COMPLETED:
            return "result_entered"
        if old in REPORTED_STATUSES and new == SCHEDULED:
            return "match_reopen"
        if old in REPORTED_STATUSES and new in REPORTED_STATUSES:
            return "result_corrected"
    elif new in REPORTED_STATUSES and any(f in changes for f in RESULT_FIELDS):
        return "result_corrected"
    if "scheduled_start" in changes or "field" in changes:
        return "rescheduled"
    return None


def _on_create_delete(created: str, deleted: str) -> Callable:
    def rule(action, changes, state):
        return {CREATE: created, DELETE: deleted}.get(action)

    return rule


def _tournament_event(action: int, changes: Mapping, state: Mapping) -> str | None:
    if action == UPDATE and "is_archived" in changes:
        return "archived" if changes["is_archived"][1] == "True" else "unarchived"
    return None


def _token_event(action: int, changes: Mapping, state: Mapping) -> str | None:
    if action == CREATE:
        return "link_issued"
    if action == UPDATE and changes.get("revoked_at", [None, "None"])[1] != "None":
        return "link_revoked"
    return None


_EVENT_RULES: dict[str, Callable[[int, Mapping, Mapping], str | None]] = {
    "soccer.Match": _match_event,
    "soccer.MatchReferee": _on_create_delete("referee_assigned", "referee_removed"),
    "soccer.MatchCapabilityToken": _token_event,
    "core.Tournament": _tournament_event,
    "core.TournamentMembership": _on_create_delete("host_added", "host_removed"),
    "core.RoleAssignment": _on_create_delete("role_granted", "role_revoked"),
}


def classify(
    label: str,
    action: int,
    changes: Mapping,
    *,
    record: Mapping | None = None,
    event: str | None = None,
    context: str | None = None,
) -> tuple[str, str | None]:
    """``(category, event)`` of an entry on a ``label`` model.

    ``changes`` maps field names (not attnames) to auditlog's ``[old, new]`` strings;
    ``record`` is the entry's ``unchanged`` values. An explicit ``event`` marker wins over
    the rules; an access event makes the entry an access entry. ``context`` (``gameplay`` or
    ``setup``) sets the category of a ``contextual`` model; elsewhere it is ignored.
    """
    tags = tags_for(label)
    category = tags.category if tags else SETUP
    if tags and tags.contextual and context in CONTEXTS:
        category = context
    if event is None and (rule := _EVENT_RULES.get(label)):
        pairs = {k: v for k, v in changes.items() if isinstance(v, list | tuple) and len(v) >= 2}
        state = {**(record or {}), **{k: v[1] for k, v in pairs.items()}}
        event = rule(action, pairs, state)
    if event in ACCESS_EVENTS:
        category = ACCESS
    return category, event


def source_of(data: Mapping, *, web: bool) -> str:
    """Where an entry's write came from: a ``source`` marker, the referee app's
    ``via_token``, a web request (``web``: a live request context with an address), else
    the system (signals, data fixes, a shell)."""
    if data.get("source"):
        return data["source"]
    if data.get("via_token"):
        return "referee_app"
    return "web" if web else "system"


def check_markers(data: Mapping) -> None:
    """Refuse a ``source``, ``event`` or ``context`` marker that is not one of the known names,
    and a ``context_match`` of the wrong shape."""
    if "source" in data and data["source"] not in SOURCES:
        raise ValueError(f"unknown audit source {data['source']!r}; one of {SOURCES}")
    if "event" in data and data["event"] not in EVENTS:
        raise ValueError(f"unknown audit event {data['event']!r}; one of {EVENTS}")
    if "context" in data and data["context"] not in CONTEXTS:
        raise ValueError(f"unknown audit context {data['context']!r}; one of {CONTEXTS}")
    if "context_match" in data:
        match = data["context_match"]
        ok = (
            isinstance(match, Mapping)
            and set(match) == {"id", "code"}
            and isinstance(match["id"], int)
            and isinstance(match["code"], str)
        )
        if not ok:
            raise ValueError('context_match must be {"id": <int>, "code": <str>}')


def write_context_of(obj: Model) -> dict:
    """``context`` / ``context_match`` markers the model derives from ``obj`` at write time.

    A row whose parents are gone (a cascade) just has no context.
    """
    tags = tags_for(obj._meta.label)
    if tags is None or not tags.write_context:
        return {}
    try:
        return import_string(tags.write_context.replace(":", "."))(obj) or {}
    except ObjectDoesNotExist:
        return {}


def replaced_involves(label: str, changes: Mapping) -> dict:
    """Ids of the OLD target of a foreign key the entry changed (``Tags.replaced``): one
    query, only when such a key changed. Keys are ``involves`` id keys."""
    tags = tags_for(label)
    out: dict[str, set] = {}
    for name, (target, id_keys) in (tags.replaced if tags else {}).items():
        change = changes.get(name)
        if not isinstance(change, list | tuple) or not (old := _ids([change[0]])):
            continue
        rows = apps.get_model(target).objects.filter(pk__in=old).values_list(*id_keys.values())
        for row in rows:
            for key, value in zip(id_keys, row, strict=True):
                out.setdefault(key, set()).update(_ids([value]))
    return {key: sorted(ids) for key, ids in out.items() if ids}


def merge_involves(involves: Mapping, extra: Mapping) -> dict:
    """``involves`` plus ``extra``'s ids (lists are unioned; a match already named stays)."""
    merged = dict(involves)
    for key, value in extra.items():
        if isinstance(value, list):
            merged[key] = sorted(set(merged.get(key, [])) | set(value))
        else:
            merged.setdefault(key, value)
    return merged
