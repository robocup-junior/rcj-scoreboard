"""Event categories: calendar items (``TeamEvent.kind``) and reminder rules name an
``EventCategory`` by its ``key``."""

import re

from django.db import transaction

from core.audience import Audience
from core.people import service as people
from core.seeded import ListError, SeededList
from core.team_events.models import SCHEDULING_VALUES, EventCategory, TeamEvent

#: Built in and not offered on events: a match and a referee's shift.
NON_EVENT_KEYS = ("match", "shift")


def _seed(key, label, who, *, scheduling="", public=False, built_in=False, needs=()):
    return EventCategory(
        key=key,
        label=label,
        built_in=built_in,
        default_who=Audience.from_who(who).to_json(),
        default_scheduling=scheduling,
        default_public=public,
        needs=list(needs),
    )


_TEAMS = ("teams", "mentors")
_ALL = ("teams", "mentors", "referees", "volunteers")
#: Avoid / Try to avoid / Info are presets: their scheduling is the point.
SEED = (
    _seed("match", "Match", _TEAMS, public=True, built_in=True),
    _seed("shift", "Shift", ("referees",), built_in=True),
    _seed("briefing", "Referee briefing", ("referees", "volunteers"), built_in=True),
    _seed("lunch", "Lunch", _ALL, public=True, built_in=True),
    _seed(
        "interview",
        "Interview",
        _TEAMS,
        public=True,
        needs=({"role": people.INTERVIEWER, "label": "Interviewer", "count": 2},),
    ),
    _seed("technical_challenge", "Technical challenge", _TEAMS, public=True),
    _seed("presentation", "Presentation", _TEAMS, public=True),
    _seed("recap", "Recap", _TEAMS),
    _seed("ceremony", "Ceremony", _ALL, public=True),
    _seed("award", "Award ceremony", _ALL, public=True),
    _seed("other", "Other", _TEAMS),
    _seed("blocked", "Avoid", (), scheduling="avoid", built_in=True),
    _seed("soft", "Try to avoid", (), scheduling="try", built_in=True),
    _seed("info", "Info", (), scheduling="info", built_in=True),
)
CATEGORIES = SeededList(
    SEED,
    no_name="Give the category a name.",
    taken="There is already a category called {}.",
    edited=(
        "label",
        "colour",
        "default_who",
        "default_scheduling",
        "default_public",
        "needs",
    ),
)
ensure = CATEGORIES.ensure
label_map = CATEGORIES.names


def categories_of(tournament, *, for_events=False) -> list[EventCategory]:
    rows = CATEGORIES.rows(tournament)
    return [r for r in rows if r.key not in NON_EVENT_KEYS] if for_events else rows


def default_scheduling(tournament, key: str) -> str:
    """The scheduling a new item of category ``key`` starts from."""
    for row in (*categories_of(tournament), *SEED):
        if row.key == key:
            return row.default_scheduling
    return ""


def attach_labels(tournament, events):
    """Hand every event the tournament's label map, so ``get_kind_display`` costs no query."""
    labels = label_map(tournament)
    events = list(events)
    for event in events:
        event._category_labels = labels
    return events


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


def clean_who(values) -> dict:
    """The default audience of the category page's ticks, as stored."""
    return Audience.from_who(values or ()).to_json()


def clean_scheduling(value) -> str:
    return value if value in SCHEDULING_VALUES else ""


def add_category(tournament, label, *, colour="", who=(), scheduling="", public=False, needs=()):
    ensure(tournament)
    category = EventCategory(
        tournament=tournament,
        label=CATEGORIES.clean_name(tournament, label),
        colour=_colour(colour),
        default_who=clean_who(who),
        default_scheduling=clean_scheduling(scheduling),
        default_public=bool(public),
        needs=_needs(needs),
    )
    CATEGORIES.place(category)
    category.save()
    return category


def _colour(value) -> str:
    value = (value or "").strip()
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else ""


def _needs(rows) -> list[dict]:
    """Needs from the page's ``(label, count)`` rows (``core.people.service.clean_needs``)."""
    try:
        return people.clean_needs(rows)
    except ValueError as exc:
        raise ListError(str(exc)) from None


def update_category(category, *, label, colour, who, scheduling, public, needs=None):
    """``needs`` (``(label, count)`` rows) replace the stored ones; ``None`` keeps them."""
    label = (label or "").strip()[:60]
    category.label = CATEGORIES.clean_name(category.tournament, label, exclude=category)
    category.colour = _colour(colour)
    category.default_who = clean_who(who)
    category.default_scheduling = clean_scheduling(scheduling)
    category.default_public = bool(public)
    if needs is not None:
        category.needs = _needs(needs)
    category.save()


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
        raise ListError("A built-in category cannot be deleted.")
    events = events_in(tournament, category.key)
    if events and move_to is None:
        raise ListError("Choose where to move the calendar items first.")
    if move_to is not None and (
        move_to.tournament_id != tournament.pk or move_to.pk == category.pk
    ):
        raise ListError("Choose another category of this tournament.")
    for event in events:
        keys = [move_to.key if k == category.key else k for k in event.categories]
        event.categories = list(dict.fromkeys(keys))
        event.kind = event.categories[0]
        event.save(update_fields=["categories", "kind", "updated_at"])
    from core.notifications.models import ReminderRule

    ReminderRule.objects.filter(tournament=tournament, category=category.key).delete()
    category.delete()
    return len(events)
