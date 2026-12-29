"""Locations by name (``room``: the room of a name, made when there is none) and the calendar
item's Location pick list: its order and headings."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models import Field

#: The Location pick list's first heading: rooms and other locations that serve no league.
SHARED_HEADING = _("Spaces & Rooms")


def for_item_picker(tournament) -> models.QuerySet[Field]:
    """The locations a calendar item may hold, in the pick list's order: by group, then by the
    first league each serves (``League.order``), then by name, so one heading's rows sit together."""
    rank = models.Case(
        *(models.When(group=g, then=i) for i, g in enumerate(Field.Group.values)),
        output_field=models.IntegerField(),
    )
    return (
        Field.objects.filter(tournament=tournament)
        .annotate(group_rank=rank, first_league=models.Min("leagues__order"))
        .order_by("group_rank", models.F("first_league").asc(nulls_first=True), "name", "pk")
        .prefetch_related("leagues")
    )


def item_heading(field: Field) -> str:
    """The Location pick list's heading of ``field``: Spaces & Rooms for a room or other location
    that serves no league; else its leagues (one value, even when it serves several), or its group
    ("Soccer fields") when it serves any league of the group."""
    leagues = sorted(field.leagues.all(), key=lambda lg: (lg.order, lg.name))
    if leagues:
        return ", ".join(lg.name for lg in leagues)
    if field.group in Field.SHARED_GROUPS:
        return str(SHARED_HEADING)
    return field.get_group_display()


def room(tournament, name: str) -> Field:
    """The location of ``tournament`` called ``name`` (case and surrounding spaces ignored),
    else a new room with that name."""
    name = " ".join(name.split())
    found = Field.objects.filter(tournament=tournament, name__iexact=name).order_by("pk").first()
    if found:
        return found
    return Field.objects.create(
        tournament=tournament,
        group=Field.Group.ROOM,
        name=name,
        short_name=Field.free_short_name(tournament.pk, name),
    )
