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

from core.models import UserPreference


@dataclass(frozen=True)
class FilterSpec:
    """``key`` names the list; each cleaner maps a raw GET string to a value, or None if invalid."""

    key: str
    fields: dict[str, Callable[[str], object | None]]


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
    state = FilterState(clear_url=f"{request.path}?clear=1")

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
