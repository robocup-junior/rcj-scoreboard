"""The displays that need no setup, and the list of public displays visitors pick from.

A ready-made display is a link the app already has: Next matches (all Soccer leagues, or one
league) and a room door per room. Like a saved display (``ScreenConfig``) each carries a public
tick; ``HiddenReadyDisplay`` rows hold the ones that are off, so a new room or league starts on.
"""

from dataclasses import dataclass
from typing import NamedTuple

from django.urls import reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.calendar.screen_setting import Setting
from core.models import Field, HiddenReadyDisplay, League
from core.numbering import natural_name_key
from core.team_events.display import public_events
from core.team_events.models import TeamEvent
from core.web.widgets import PickGroup

NEXT_MATCHES, ROOM_DOORS = _("Next matches"), _("Room doors")


@dataclass
class ReadyDisplay:
    key: str
    group: str
    label: str
    shows: str
    path: str
    public: bool
    # The leagues it spans: whoever changes its tick must set up screens for all of them.
    league_pks: frozenset


def display_path(slug: str, config) -> str:
    """The venue screen address of a saved display: what a visitor's Show opens."""
    return reverse(
        "tournament:venue_screen", kwargs={"slug": slug}, query=Setting.from_config(config).query()
    )


def ready_displays(tournament, language="") -> list[ReadyDisplay]:
    """``language``: the one the links open in; without it, that of the browser."""
    slug = tournament.slug
    fixed = {"lang": language} if language else {}
    hidden = set(
        HiddenReadyDisplay.objects.filter(tournament=tournament).values_list("key", flat=True)
    )
    leagues = list(tournament.leagues.order_by("order", "name"))
    soccer = [lg for lg in leagues if lg.league_type == League.Type.SOCCER]
    rows = []
    if soccer:
        rows.append(
            ReadyDisplay(
                "next",
                NEXT_MATCHES,
                gettext("All Soccer leagues"),
                ", ".join(lg.abbrev for lg in soccer),
                reverse("soccer:next_matches", kwargs={"slug": slug}, query=fixed),
                "next" not in hidden,
                frozenset(lg.pk for lg in soccer),
            )
        )
    for lg in soccer:
        key = f"next-{lg.pk}"
        rows.append(
            ReadyDisplay(
                key,
                NEXT_MATCHES,
                lg.name,
                lg.abbrev,
                reverse(
                    "soccer:league_next_matches",
                    kwargs={"slug": slug, "abbrev": lg.abbrev},
                    query=fixed,
                ),
                key not in hidden,
                frozenset([lg.pk]),
            )
        )
    everything = frozenset(lg.pk for lg in leagues)
    rooms = sorted(tournament.fields.filter(group=Field.Group.ROOM), key=natural_name_key)
    for room in rooms:
        key = f"room-{room.pk}"
        rows.append(
            ReadyDisplay(
                key,
                ROOM_DOORS,
                room.name,
                gettext("Its interviews, now and next"),
                reverse(
                    "tournament:venue_screen",
                    kwargs={"slug": slug},
                    query={"room": room.pk, **fixed},
                ),
                key not in hidden,
                everything,
            )
        )
    return rows


class PublicDisplay(NamedTuple):
    key: str
    group: str  # the heading in the visitors' pick list
    label: str
    path: str


def public_displays(tournament, ready=None) -> list[PublicDisplay]:
    """What a visitor may pick: the public saved displays, then the public ready-made ones.
    ``ready`` is the page's ``ready_displays`` rows, when it has them. A
    display whose leagues were all deleted shows nothing, so it is left out. A room door is left
    out while its room has no public interview: the door hides the room's name then, because the
    room might only be known to staff (``core.calendar.screen.interview_door``)."""
    configs = tournament.screen_configs.filter(public=True).prefetch_related("leagues")
    shown = []
    for config in configs:
        leagues = sorted(config.leagues.all(), key=lambda lg: (lg.order, lg.pk))
        if leagues:
            label = f"{config.name} · {', '.join(lg.abbrev for lg in leagues)}"
            shown.append(
                PublicDisplay(
                    f"display-{config.pk}",
                    gettext("Displays"),
                    label,
                    display_path(tournament.slug, config),
                )
            )
    # Rooms with a public interview, read only when a room door is public.
    rooms: set[int] | None = None
    for row in ready_displays(tournament) if ready is None else ready:
        if not row.public:
            continue
        if row.group == ROOM_DOORS:
            if rooms is None:
                rooms = {
                    pk
                    for event in public_events(tournament)
                    if event.kind == TeamEvent.Kind.INTERVIEW
                    for pk in event.field_ids
                }
            if int(row.key.removeprefix("room-")) not in rooms:
                continue
        shown.append(PublicDisplay(row.key, row.group, row.label, row.path))
    return shown


def public_choices(tournament) -> list[tuple]:
    """``public_displays`` as grouped pick list choices: ``[(PickGroup, [(key, label)])]``."""
    groups: dict[str, list] = {}
    for display in public_displays(tournament):
        groups.setdefault(display.group, []).append((display.key, display.label))
    return [(PickGroup(heading), rows) for heading, rows in groups.items()]
