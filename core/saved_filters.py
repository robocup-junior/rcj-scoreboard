"""Per-user saved list filters, restored when a list is opened without a query string.

A list view declares a ``FilterSpec`` and calls ``resolve_filters``. A request carrying any
of the spec's fields is a deliberate choice and is saved; a bare request restores the last
saved choice; ``?clear=1`` forgets it. Anonymous users get the GET values and nothing else.

Rows store the raw strings GET would carry, not cleaned objects, so a restore re-runs the
cleaners and a value that stopped being valid (a deleted league, a hidden team) is dropped.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlencode

from core.models import League, UserPreference
from core.nav import safe_next_url


@dataclass(frozen=True)
class FilterSpec:
    """``key`` names the list; each cleaner maps a raw GET string to a value, or None if invalid."""

    key: str
    fields: dict[str, Callable[[str], object | None]]
    #: Fields that take several values (``?cat=a&cat=b``); they are joined with commas.
    multi: frozenset[str] = frozenset()


@dataclass
class FilterState:
    values: dict = field(default_factory=dict)
    restored: bool = False
    saved_at: datetime | None = None
    clear_url: str = ""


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
    clear_params = {
        "clear": 1,
        **({"next": next_url} if (next_url := safe_next_url(request)) else {}),
    }
    state = FilterState(clear_url=f"{request.path}?{urlencode(clear_params)}")

    if request.GET.get("clear"):
        if authenticated:
            _save(user, tournament, spec, {})
        return state

    if any(name in request.GET for name in spec.fields):
        state.values, raws = _clean(spec, request.GET)
        if authenticated:
            _save(user, tournament, spec, raws)
        return state

    if not authenticated:
        return state

    row = UserPreference.objects.filter(user=user, tournament=tournament, key=spec.key).first()
    if row is None:
        return state
    stored = row.value if isinstance(row.value, dict) else {}
    state.values, raws = _clean(spec, stored)
    if raws != stored:
        _save(user, tournament, spec, raws)
    if state.values:
        state.restored = True
        state.saved_at = row.updated_at
    return state


def clean_text(raw: str) -> str | None:
    """Cleaner for a free-text field: ``resolve_filters`` already stripped and dropped blanks."""
    return raw


def league_cleaner(tournament) -> Callable[[str], League | None]:
    """Cleaner for a league id; one outside ``tournament`` (or since deleted) cleans to None."""

    def clean(raw: str) -> League | None:
        if not raw.isdigit():
            return None
        return (
            League.objects.filter(tournament=tournament, pk=int(raw))
            .select_related("inspection_profile")
            .first()
        )

    return clean


def leagues_cleaner(tournament) -> Callable[[str], list[League] | None]:
    """Cleaner for a comma list of league ids (a ``multi`` field); ids outside ``tournament``
    drop, and none left cleans to None. The value is the leagues in tournament order."""

    def clean(raw: str) -> list[League] | None:
        ids = [int(t) for t in raw.split(",") if t.strip().isdigit() and len(t.strip()) < 19]
        if not ids:
            return None
        leagues = list(
            League.objects.filter(tournament=tournament, pk__in=ids)
            .select_related("inspection_profile")
            .order_by("order", "abbrev")
        )
        return leagues or None

    return clean


def filter_chips(spec: FilterSpec, active: dict, next_url: str | None = None) -> list[dict]:
    """One chip per active field, ``active`` mapping field -> ``(label, text, raw GET value)``.

    A ``multi`` field's ``text`` is a list of ``(value, text)`` pairs and its raw value the
    comma list: it gets one chip per value, and a chip's remove link drops just that value.

    A chip's remove link carries every other active value and the emptied field, so the request
    still names all of the spec's fields (a request carrying any of them is a full choice).
    ``next_url`` (the validated Back target) rides along so the Back link survives filtering.
    """

    def link(overrides: dict) -> str:
        params = {
            other: overrides.get(other, active[other][2] if other in active else "")
            for other in spec.fields
        }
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
    choices: tuple = (),
    next_url: str | None = None,
) -> dict:
    """What ``_saved_filter_bar.html`` needs: ``state``, ``chips`` and ``count_label``.

    ``league`` and ``q`` are the fields every list shares; ``choices`` adds one chip per further
    field, as ``(field, label, {value: text})``, after them. The chips come from
    ``filter_chips``: a chip's remove link carries every other active value and the emptied
    field. ``next_url`` (the validated Back target) rides along so the Back link survives
    filtering.
    """
    values = state.values
    active = {}  # field -> (label, text, raw GET value)
    if "league" in values:
        leagues = values["league"]
        if not isinstance(leagues, (list, tuple)):  # a spec whose league field is single
            leagues = [leagues]
        active["league"] = (
            "League",
            [(str(lg.pk), lg.abbrev) for lg in leagues],
            ",".join(str(lg.pk) for lg in leagues),
        )
    if "q" in values:
        active["q"] = ("Name", values["q"], values["q"])
    for name, label, texts in choices:
        if name in values:
            active[name] = (label, texts[values[name]], values[name])

    # "30 referees" unfiltered, "12 of 30 referees" when a filter is active.
    unit = noun if total == 1 else f"{noun}s"
    return {
        "state": state,
        "chips": filter_chips(spec, active, next_url),
        "count_label": f"{shown} of {total} {unit}" if values else f"{total} {unit}",
    }
