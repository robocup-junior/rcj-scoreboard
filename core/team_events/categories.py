"""Event categories (P-C2): the seed, the lookups and the one delete rule.

A category is a tournament-local row (``EventCategory``) keyed like the old ``TeamEvent.kind``
values, so reminder rules that narrow by category keep working. ``ensure`` seeds the rows a
tournament starts with; it runs when a tournament is created, in the migration for existing
ones, and (cheaply, once per request) wherever the rows are read.
"""

from __future__ import annotations

from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext_lazy, gettext_noop

from core import audience as audience_module
from core.activity.audit import created_changes, log_bulk, not_yet_logged, seed_context
from core.models import Tournament
from core.people import seats as people
from core.team_events.models import (
    SCHEDULING_CHOICES,
    SCHEDULING_VALUES,
    WHO_VALUES,
    EventCategory,
    TeamEvent,
)

#: Built in and not offered on events: a match and a referee's shift.
__all__ = ["SCHEDULING_CHOICES"]  # re-exported for the views
NON_EVENT_KEYS = ("match", "shift")


@dataclass(frozen=True)
class Seed:
    key: str
    label: str
    who: tuple[str, ...]
    scheduling: str = ""
    public: bool = False
    built_in: bool = False
    needs: tuple = ()


_TEAMS = ("teams", "mentors")
_ALL = ("teams", "mentors", "referees", "volunteers")
#: In display order. Avoid / Try to avoid / Info are presets: their scheduling is the point.
SEED = (
    Seed("match", gettext_noop("Match"), _TEAMS, public=True, built_in=True),
    Seed("shift", gettext_noop("Shift"), ("referees",), built_in=True),
    Seed(
        "briefing",
        gettext_noop("Referee briefing"),
        ("referees", "volunteers"),
        built_in=True,
    ),
    Seed("lunch", gettext_noop("Lunch"), _ALL, public=True, built_in=True),
    Seed(
        "interview",
        gettext_noop("Interview"),
        _TEAMS,
        public=True,
        needs=({"role": people.INTERVIEWER, "label": "Interviewer", "count": 2},),
    ),
    Seed("technical_challenge", gettext_noop("Technical challenge"), _TEAMS, public=True),
    Seed("presentation", gettext_noop("Presentation"), _TEAMS, public=True),
    Seed("recap", gettext_noop("Recap"), _TEAMS),
    Seed("ceremony", gettext_noop("Ceremony"), _ALL, public=True),
    Seed("award", gettext_noop("Award ceremony"), _ALL, public=True),
    Seed("other", gettext_noop("Other"), _TEAMS),
    Seed("blocked", gettext_noop("Avoid"), (), scheduling="avoid", built_in=True),
    Seed("soft", gettext_noop("Try to avoid"), (), scheduling="try", built_in=True),
    Seed("info", gettext_noop("Info"), (), scheduling="info", built_in=True),
)
SEED_BY_KEY = {s.key: s for s in SEED}


def shown_name(key: str, label: str):
    """The name of a category, in the reader's language where it is still the app's own (lazy, so
    one list serves several readers). A name an organizer wrote stays as typed."""
    seed = SEED_BY_KEY.get(key)
    return gettext_lazy(label) if seed is not None and seed.label == label else label


def shown_label(event):
    """The name of ``event``'s category for the reader."""
    return shown_name(event.kind, event.get_kind_display())


def seed_rows(tournament_id: int, model=EventCategory) -> list:
    return [
        model(
            tournament_id=tournament_id,
            key=s.key,
            label=s.label,
            order=i * 10,
            built_in=s.built_in,
            default_who=audience_module.from_who(s.who),
            default_scheduling=s.scheduling,
            default_public=s.public,
            needs=[dict(n) for n in s.needs],
        )
        for i, s in enumerate(SEED)
    ]


def ensure(tournament) -> None:
    """Make sure the tournament has its seeded categories; never touches existing rows.

    A write: only a tournament's creation and the POST paths that change categories call it.
    Each seeded row gets its own CREATE entry, marked as a seed (``source: system``)."""
    have = set(EventCategory.objects.filter(tournament=tournament).values_list("key", flat=True))
    if have:
        return
    with transaction.atomic(), seed_context("event_categories"):
        EventCategory.objects.bulk_create(seed_rows(tournament.pk), ignore_conflicts=True)
        log_bulk(
            not_yet_logged(EventCategory.objects.filter(tournament=tournament)),
            action=LogEntry.Action.CREATE,
            actor=None,
            changes_for=created_changes,
        )


def categories_of(tournament, *, for_events=False) -> list[EventCategory]:
    """The tournament's categories. Reading never writes: a tournament with no stored rows (one
    made outside the app) is shown the seed as unsaved rows, which ``ensure`` stores."""
    rows = list(EventCategory.objects.filter(tournament=tournament))
    if not rows:
        rows = seed_rows(tournament.pk)
    if for_events:
        rows = [r for r in rows if r.key not in NON_EVENT_KEYS]
    return rows


def label_map(tournament) -> dict[str, str]:
    return {c.key: c.label for c in categories_of(tournament)}


def default_scheduling(tournament, key: str) -> str:
    """The scheduling a new item of category ``key`` starts from."""
    for c in categories_of(tournament):
        if c.key == key:
            return c.default_scheduling
    seed = SEED_BY_KEY.get(key)
    return seed.scheduling if seed else ""


def attach_labels(tournament, events):
    """Hand every event the tournament's label map, so ``get_kind_display`` costs no query."""
    labels = label_map(tournament)
    events = list(events)
    for event in events:
        event._category_labels = labels
    return events


def label_of(tournament, key: str) -> str:
    return label_map(tournament).get(key) or key.replace("_", " ").capitalize()


def primary(tournament, event) -> EventCategory | None:
    keys = event.categories or [event.kind]
    by_key = {c.key: c for c in categories_of(tournament)}
    return by_key.get(keys[0])


def item_counts(tournament) -> dict[str, int]:
    """Items per category key. Events count under every category they carry."""
    counts: dict[str, int] = {}
    for kinds in TeamEvent.objects.filter(tournament=tournament).values_list(
        "categories", flat=True
    ):
        for key in kinds or ():
            counts[key] = counts.get(key, 0) + 1
    from soccer.models import Match

    counts["match"] = Match.objects.filter(stage__league__tournament=tournament).count()
    return counts


def slugify_key(label: str, taken: set[str]) -> str:
    from django.utils.text import slugify

    base = (slugify(label).replace("-", "_") or "category")[:36]
    key, n = base, 2
    while key in taken:
        key = f"{base}_{n}"
        n += 1
    return key


def clean_who(values) -> dict:
    """The default audience of the category page's ticks (``core.audience.from_who``)."""
    return audience_module.from_who([w for w in WHO_VALUES if w in set(values or ())])


def clean_scheduling(value) -> str:
    return value if value in SCHEDULING_VALUES else ""


class CategoryError(Exception):
    pass


def add_category(tournament, label, *, colour="", who=(), scheduling="", public=False, needs=()):
    ensure(tournament)
    label = (label or "").strip()
    if not label:
        raise CategoryError("Give the category a name.")
    if len(label) > 60:
        raise CategoryError("The name is too long (60 characters at most).")
    existing = categories_of(tournament)
    if any(c.label.lower() == label.lower() for c in existing):
        raise CategoryError(f"There is already a category called {label}.")
    key = slugify_key(label, {c.key for c in existing})
    return EventCategory.objects.create(
        tournament=tournament,
        key=key,
        label=label,
        colour=_colour(colour),
        order=max((c.order for c in existing), default=0) + 10,
        default_who=clean_who(who),
        default_scheduling=clean_scheduling(scheduling),
        default_public=bool(public),
        needs=_needs(needs),
    )


def _colour(value) -> str:
    import re

    value = (value or "").strip()
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else ""


def _needs(rows) -> list[dict]:
    """Needs from the page's ``(label, count)`` rows (``core.people.seats.clean_needs``)."""
    try:
        return people.clean_needs(rows)
    except ValueError as exc:
        raise CategoryError(str(exc)) from None


def update_category(category, *, label, colour, who, scheduling, public, order=None, needs=None):
    """``needs`` (``(label, count)`` rows) replace the stored ones; ``None`` keeps them."""
    label = (label or "").strip()
    if not label:
        raise CategoryError("Give the category a name.")
    clash = (
        EventCategory.objects.filter(tournament=category.tournament, label__iexact=label)
        .exclude(pk=category.pk)
        .exists()
    )
    if clash:
        raise CategoryError(f"There is already a category called {label}.")
    category.label = label[:60]
    category.colour = _colour(colour)
    category.default_who = clean_who(who)
    category.default_scheduling = clean_scheduling(scheduling)
    category.default_public = bool(public)
    if needs is not None:
        category.needs = _needs(needs)
    if order is not None:
        category.order = order
    category.save()
    return category


def events_in(tournament, key):
    return [
        e for e in TeamEvent.objects.filter(tournament=tournament) if key in (e.categories or [])
    ]


@transaction.atomic
def delete_category(category, *, move_to=None):
    """Delete a category. Events carrying it move to ``move_to`` (a category of the same
    tournament; replaces the key where it stood). Built-in rows and categories that match or
    shift items depend on cannot go."""
    tournament = category.tournament
    if category.key in NON_EVENT_KEYS or category.built_in:
        raise CategoryError("A built-in category cannot be deleted.")
    events = events_in(tournament, category.key)
    if events and move_to is None:
        raise CategoryError("Choose where to move the calendar items first.")
    if move_to is not None and (
        move_to.tournament_id != tournament.pk or move_to.pk == category.pk
    ):
        raise CategoryError("Choose another category of this tournament.")
    for event in events:
        keys = [move_to.key if k == category.key else k for k in event.categories]
        event.categories = list(dict.fromkeys(keys))
        event.kind = event.categories[0]
        event.save(update_fields=["categories", "kind", "updated_at"])
    from core.notifications.models import ReminderRule

    ReminderRule.objects.filter(tournament=tournament, category=category.key).delete()
    category.delete()
    return len(events)


@receiver(post_save, sender=Tournament, dispatch_uid="core.team_events.categories.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
