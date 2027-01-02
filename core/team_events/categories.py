"""Event categories (P-C2): the seed, the lookups and the one delete rule."""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, gettext_noop

from core import audience as audience_module
from core.models import Tournament
from core.people import seats as people
from core.seeded_vocab import attach_map, clean_vocab_name, ensure_seeded, unique_slug
from core.team_events.models import (
    SCHEDULING_CHOICES,
    SCHEDULING_VALUES,
    WHO_VALUES,
    EventCategory,
    TeamEvent,
)

__all__ = ["SCHEDULING_CHOICES"]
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
        needs=({"role": people.INTERVIEWER, "label": "Interviewer", "count": 2},),  # not translated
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
    """Make sure the tournament has its seeded categories; never touches existing rows."""
    ensure_seeded(EventCategory, tournament, seed_rows, "event_categories")


def categories_of(tournament, *, for_events=False) -> list[EventCategory]:
    rows = list(EventCategory.objects.filter(tournament=tournament)) or seed_rows(tournament.pk)
    return [r for r in rows if r.key not in NON_EVENT_KEYS] if for_events else rows


def label_map(tournament) -> dict[str, str]:
    return {c.key: c.label for c in categories_of(tournament)}


def default_scheduling(tournament, key: str) -> str:
    for c in categories_of(tournament):
        if c.key == key:
            return c.default_scheduling
    seed = SEED_BY_KEY.get(key)
    return seed.scheduling if seed else ""


def attach_labels(tournament, events):
    """Hand every event the tournament's label map, so ``get_kind_display`` costs no query."""
    return attach_map(events, "_category_labels", label_map(tournament))


def label_of(tournament, key: str) -> str:
    return label_map(tournament).get(key) or key.replace("_", " ").capitalize()


def primary(tournament, event) -> EventCategory | None:
    keys = event.categories or [event.kind]
    return {c.key: c for c in categories_of(tournament)}.get(keys[0])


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
    return unique_slug(label, taken, max_length=40, fallback="category", sep="_")


def clean_who(values) -> dict:
    return audience_module.from_who([w for w in WHO_VALUES if w in set(values or ())])


def clean_scheduling(value) -> str:
    return value if value in SCHEDULING_VALUES else ""


class CategoryError(Exception):
    pass


def _clean_label(tournament, label, *, exclude_pk=None) -> str:
    return clean_vocab_name(
        label,
        EventCategory.objects.filter(tournament=tournament),
        field="label",
        error_cls=CategoryError,
        blank_msg=_("Give the category a name."),
        dup_msg=_("There is already a category called {name}."),
        exclude_pk=exclude_pk,
    )


def _colour(value) -> str:
    value = (value or "").strip()
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else ""


def _needs(rows) -> list[dict]:
    try:
        return people.clean_needs(rows)
    except ValueError as exc:
        raise CategoryError(str(exc)) from None


def add_category(tournament, label, *, colour="", who=(), scheduling="", public=False, needs=()):
    ensure(tournament)
    label = _clean_label(tournament, label)
    existing = categories_of(tournament)
    return EventCategory.objects.create(
        tournament=tournament,
        key=slugify_key(label, {c.key for c in existing}),
        label=label,
        colour=_colour(colour),
        order=max((c.order for c in existing), default=0) + 10,
        default_who=clean_who(who),
        default_scheduling=clean_scheduling(scheduling),
        default_public=bool(public),
        needs=_needs(needs),
    )


def update_category(category, *, label, colour, who, scheduling, public, order=None, needs=None):
    category.label = _clean_label(category.tournament, label, exclude_pk=category.pk)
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
    tournament = category.tournament
    if category.key in NON_EVENT_KEYS or category.built_in:
        raise CategoryError(_("A built-in category cannot be deleted."))
    events = events_in(tournament, category.key)
    if events and move_to is None:
        raise CategoryError(_("Choose where to move the calendar items first."))
    if move_to is not None and (
        move_to.tournament_id != tournament.pk or move_to.pk == category.pk
    ):
        raise CategoryError(_("Choose another category of this tournament."))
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
