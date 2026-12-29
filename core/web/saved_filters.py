"""Per-user saved list filters, restored when a list is opened without a query string.

A list view declares a ``FilterSpec`` and calls ``resolve_filters``. A request carrying any
of the spec's fields is a deliberate choice and is saved; a bare request restores the last
saved choice; ``?clear=1`` forgets it. ``?once=1`` (``ONCE_PARAM``: a link from elsewhere, such
as a league square) applies the request's fields to that visit alone and keeps the saved choice.
Anonymous users get the GET values and nothing else.

Rows store the raw strings GET would carry, not cleaned objects, so a restore re-runs the
cleaners and a value that stopped being valid (a deleted league, a hidden team) is dropped.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlencode

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext_lazy

from core.ids import parse_pk
from core.models import League, UserPreference
from core.web.nav import safe_next_url

PINS = "sidebar_pins"

#: Marks a link's filter as one-off: shown on this visit, never saved over the list's own.
ONCE_PARAM = "once"


@dataclass(frozen=True)
class FilterSpec:
    """``key`` names the list; each cleaner maps a raw GET string to a value, or None if invalid."""

    key: str
    fields: dict[str, Callable[[str], object | None]]
    #: Fields that take several values (``?cat=a&cat=b``); they are joined with commas.
    multi: frozenset[str] = frozenset()
    #: Parameters that are not filters but belong to the page (``?sport=``): the clear link and
    #: the chips' remove links carry them, they are never saved.
    carry: tuple[str, ...] = ()
    #: The parameter that forgets the saved filter; a page with two filter bars gives each its own.
    clear_param: str = "clear"


@dataclass
class FilterState:
    values: dict = field(default_factory=dict)
    restored: bool = False
    saved_at: datetime | None = None
    clear_url: str = ""
    #: The ``spec.carry`` parameters of this request, for the links that stay on the page.
    carry: dict = field(default_factory=dict)
    #: The raw GET strings of ``values``: what a second filter bar on the same page carries as
    #: hidden inputs so that submitting one bar keeps the other's choice in the URL.
    raw: dict = field(default_factory=dict)


def _clean(spec: FilterSpec, raw_values) -> tuple[dict, dict]:
    """Return ``(cleaned values, the raw strings they came from)``; invalid or empty ones drop."""
    values, raws = {}, {}
    for name, cleaner in spec.fields.items():
        if name in spec.multi and hasattr(raw_values, "getlist"):
            raw = ",".join(v.strip() for v in raw_values.getlist(name) if isinstance(v, str))
        else:
            raw = raw_values.get(name)
        if not isinstance(raw, str):
            continue
        raw = raw.strip()
        if not raw:
            continue
        cleaned = cleaner(raw)
        if cleaned is not None:
            values[name], raws[name] = cleaned, raw
    return values, raws


def _save(user, tournament, spec: FilterSpec, raws: dict) -> None:
    identity = {"user": user, "tournament": tournament, "key": spec.key}
    if raws:
        UserPreference.objects.update_or_create(**identity, defaults={"value": raws})
    else:
        UserPreference.objects.filter(**identity).delete()


def resolve_filters(request, tournament, spec: FilterSpec) -> FilterState:
    user = request.user
    authenticated = user.is_authenticated
    # ``next`` is the Back link's round-trip, not a filter field: it is carried, never saved.
    carry = {name: request.GET[name] for name in spec.carry if request.GET.get(name)}
    clear_params = {
        spec.clear_param: 1,
        **carry,
        **({"next": next_url} if (next_url := safe_next_url(request)) else {}),
    }
    state = FilterState(clear_url=f"{request.path}?{urlencode(clear_params)}", carry=carry)

    if request.GET.get(spec.clear_param):
        if authenticated:
            _save(user, tournament, spec, {})
        return state

    if any(name in request.GET for name in spec.fields):
        state.values, raws = _clean(spec, request.GET)
        state.raw = raws
        if authenticated and not request.GET.get(ONCE_PARAM):
            _save(user, tournament, spec, raws)
        return state

    if not authenticated:
        return state

    row = UserPreference.objects.filter(user=user, tournament=tournament, key=spec.key).first()
    if row is None:
        return state
    stored = row.value if isinstance(row.value, dict) else {}
    state.values, raws = _clean(spec, stored)
    state.raw = raws
    if raws != stored:
        _save(user, tournament, spec, raws)
    if state.values:
        state.restored = True
        state.saved_at = row.updated_at
    return state


def preferences(request, slug: str) -> dict:
    """The signed-in user's preference rows in tournament ``slug`` (key -> value), read once per
    request: the sidebar's filter dots (each render of the shell, the calendar's list included)
    and the calendar's grid size share the one query. Read after the request's own saves."""
    cache = request.__dict__.setdefault("_rcj_preferences", {})
    if slug not in cache:
        cache[slug] = dict(
            UserPreference.objects.filter(user=request.user, tournament__slug=slug).values_list(
                "key", "value"
            )
        )
    return cache[slug]


def clean_text(raw: str) -> str | None:
    """Cleaner for a free-text field: ``resolve_filters`` already stripped and dropped blanks."""
    return raw


def multi_cleaner(valid) -> Callable[[str], list[str] | None]:
    """Cleaner for a comma list of values out of ``valid`` (a ``multi`` field)."""

    def clean(raw: str) -> list[str] | None:
        return [value for value in dict.fromkeys(raw.split(",")) if value in valid] or None

    return clean


def leagues_cleaner(tournament, within=None) -> Callable[[str], list[League] | None]:
    """Cleaner for a comma list of league ids (a ``multi`` field); ids outside ``tournament``
    (or, when given, outside the ``within`` league ids) drop, and none left cleans to None. The
    value is the leagues in tournament order."""

    def clean(raw: str) -> list[League] | None:
        ids = [pk for t in raw.split(",") if (pk := parse_pk(t)) is not None]
        if not ids:
            return None
        found = League.objects.filter(tournament=tournament, pk__in=ids).select_related(
            "inspection_setup"
        )
        if within is not None:
            found = found.filter(pk__in=within)
        leagues = list(found.order_by("order", "abbrev"))
        return leagues or None

    return clean


def sport_key(base: str, sport: str | None = None) -> str:
    """The list key of a page that has one filter per sport (``?sport=``): ``base`` or ``base:sport``."""
    return f"{base}:{sport}" if sport else base


#: The count of a filtered list by its ``noun``: (when filtered, unfiltered).
_TRANSLATED_COUNTS = {
    "application": (
        ngettext_lazy(
            "%(shown)s of %(total)s application", "%(shown)s of %(total)s applications", "total"
        ),
        ngettext_lazy("%(total)s application", "%(total)s applications", "total"),
    ),
    "assignment": (
        ngettext_lazy(
            "%(shown)s of %(total)s assignment", "%(shown)s of %(total)s assignments", "total"
        ),
        ngettext_lazy("%(total)s assignment", "%(total)s assignments", "total"),
    ),
    "checklist": (
        ngettext_lazy(
            "%(shown)s of %(total)s checklist", "%(shown)s of %(total)s checklists", "total"
        ),
        ngettext_lazy("%(total)s checklist", "%(total)s checklists", "total"),
    ),
    "document": (
        ngettext_lazy(
            "%(shown)s of %(total)s document", "%(shown)s of %(total)s documents", "total"
        ),
        ngettext_lazy("%(total)s document", "%(total)s documents", "total"),
    ),
    "league": (
        ngettext_lazy("%(shown)s of %(total)s league", "%(shown)s of %(total)s leagues", "total"),
        ngettext_lazy("%(total)s league", "%(total)s leagues", "total"),
    ),
    "module": (
        ngettext_lazy("%(shown)s of %(total)s module", "%(shown)s of %(total)s modules", "total"),
        ngettext_lazy("%(total)s module", "%(total)s modules", "total"),
    ),
    "open to-do": (
        ngettext_lazy(
            "%(shown)s of %(total)s open to-do", "%(shown)s of %(total)s open to-dos", "total"
        ),
        ngettext_lazy("%(total)s open to-do", "%(total)s open to-dos", "total"),
    ),
    "person": (
        ngettext_lazy("%(shown)s of %(total)s person", "%(shown)s of %(total)s people", "total"),
        ngettext_lazy("%(total)s person", "%(total)s people", "total"),
    ),
    "referee": (
        ngettext_lazy("%(shown)s of %(total)s referee", "%(shown)s of %(total)s referees", "total"),
        ngettext_lazy("%(total)s referee", "%(total)s referees", "total"),
    ),
    "reviewer": (
        ngettext_lazy(
            "%(shown)s of %(total)s reviewer", "%(shown)s of %(total)s reviewers", "total"
        ),
        ngettext_lazy("%(total)s reviewer", "%(total)s reviewers", "total"),
    ),
    "row": (
        ngettext_lazy("%(shown)s of %(total)s row", "%(shown)s of %(total)s rows", "total"),
        ngettext_lazy("%(total)s row", "%(total)s rows", "total"),
    ),
    "rule set": (
        ngettext_lazy(
            "%(shown)s of %(total)s rule set", "%(shown)s of %(total)s rule sets", "total"
        ),
        ngettext_lazy("%(total)s rule set", "%(total)s rule sets", "total"),
    ),
    "run": (
        ngettext_lazy("%(shown)s of %(total)s run", "%(shown)s of %(total)s runs", "total"),
        ngettext_lazy("%(total)s run", "%(total)s runs", "total"),
    ),
    "scoring graph": (
        ngettext_lazy(
            "%(shown)s of %(total)s scoring graph",
            "%(shown)s of %(total)s scoring graphs",
            "total",
        ),
        ngettext_lazy("%(total)s scoring graph", "%(total)s scoring graphs", "total"),
    ),
    "template": (
        ngettext_lazy(
            "%(shown)s of %(total)s template", "%(shown)s of %(total)s templates", "total"
        ),
        ngettext_lazy("%(total)s template", "%(total)s templates", "total"),
    ),
    "tile": (
        ngettext_lazy("%(shown)s of %(total)s tile", "%(shown)s of %(total)s tiles", "total"),
        ngettext_lazy("%(total)s tile", "%(total)s tiles", "total"),
    ),
    "type": (
        ngettext_lazy("%(shown)s of %(total)s type", "%(shown)s of %(total)s types", "total"),
        ngettext_lazy("%(total)s type", "%(total)s types", "total"),
    ),
    "volunteer": (
        ngettext_lazy(
            "%(shown)s of %(total)s volunteer", "%(shown)s of %(total)s volunteers", "total"
        ),
        ngettext_lazy("%(total)s volunteer", "%(total)s volunteers", "total"),
    ),
    "team": (
        ngettext_lazy("%(shown)s of %(total)s team", "%(shown)s of %(total)s teams", "total"),
        ngettext_lazy("%(total)s team", "%(total)s teams", "total"),
    ),
    "match": (
        ngettext_lazy("%(shown)s of %(total)s match", "%(shown)s of %(total)s matches", "total"),
        ngettext_lazy("%(total)s match", "%(total)s matches", "total"),
    ),
}


def count_label(
    shown: int, total: int, noun: str, *, filtered: bool, plural: str | None = None
) -> str:
    """ "30 referees" unfiltered, "12 of 30 referees" when a filter is active, translated for the
    nouns of ``_TRANSLATED_COUNTS``; for any other, ``plural`` overrides the default
    ``noun + "s"`` ("rounds" of "round")."""
    if noun in _TRANSLATED_COUNTS:
        some, every = _TRANSLATED_COUNTS[noun]
        return (some if filtered else every) % {"shown": shown, "total": total}
    unit = noun if total == 1 else plural or f"{noun}s"
    return f"{shown} of {total} {unit}" if filtered else f"{total} {unit}"  # not translated


def filter_chips(
    spec: FilterSpec, active: dict, next_url: str | None = None, carry: dict | None = None
) -> list[dict]:
    """One chip per active field, ``active`` mapping field -> ``(label, text, raw GET value)``.

    A ``multi`` field's ``text`` is a list of ``(value, text)`` pairs and its raw value the
    comma list: it gets one chip per value, and a chip's remove link drops just that value.

    A chip's remove link carries every other active value and the emptied field, so the request
    still names all of the spec's fields (a request carrying any of them is a full choice).
    ``next_url`` (the validated Back target) and ``carry`` (the spec's page parameters) ride along
    so the Back link and the page's sport survive filtering.
    """

    def link(overrides: dict) -> str:
        params = {
            other: overrides.get(other, active[other][2] if other in active else "")
            for other in spec.fields
        }
        params.update(carry or {})
        if next_url:
            params["next"] = next_url
        return "?" + urlencode(params)

    chips = []
    for name, (label, text, _raw) in active.items():
        if name in spec.multi:
            values = [value for value, _ in text]
            for value, value_text in text:
                rest = ",".join(v for v in values if v != value)
                chips.append({"label": label, "text": value_text, "remove_url": link({name: rest})})
        else:
            chips.append({"label": label, "text": text, "remove_url": link({name: ""})})
    return chips


def filter_bar_context(
    spec: FilterSpec,
    state: FilterState,
    *,
    shown: int,
    total: int,
    noun: str,
    plural: str = "",
    choices: tuple = (),
    next_url: str | None = None,
    q_label: str = gettext_lazy("Name"),
    league_field: str | None = "league",
    q_field: str = "q",
) -> dict:
    """What ``_saved_filter_bar.html`` needs: ``state``, ``chips`` and ``count_label``.

    ``league`` and ``q`` (or the ``league_field`` / ``q_field`` a page names them, ``q_label`` the
    chip's label) are the fields every list shares; ``choices`` adds one chip per further
    field, as ``(field, label, {value: text})``, after them (a ``multi`` field: one chip per
    value). The chips come from ``filter_chips``: a chip's remove link carries every other
    active value and the emptied field. ``next_url`` (the validated Back target) rides along so
    the Back link survives filtering. ``plural`` as in :func:`count_label`.
    """
    values = state.values
    active = {}  # field -> (label, text, raw GET value)
    if league_field in values:
        leagues = values[league_field]
        if not isinstance(leagues, (list, tuple)):  # a spec whose league field is single
            leagues = [leagues]
        active[league_field] = (
            _("League"),
            [(str(lg.pk), lg.abbrev) for lg in leagues],
            ",".join(str(lg.pk) for lg in leagues),
        )
    if q_field in values:
        active[q_field] = (q_label, values[q_field], values[q_field])
    for name, label, texts in choices:
        if name not in values:
            continue
        value = values[name]
        if isinstance(value, list):
            active[name] = (label, [(v, texts[v]) for v in value], ",".join(value))
        else:
            active[name] = (label, texts[value], value)

    return {
        "state": state,
        "chips": filter_chips(spec, active, next_url, state.carry),
        "count_label": count_label(shown, total, noun, filtered=bool(values), plural=plural),
    }
