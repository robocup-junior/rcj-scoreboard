"""Locations by name: the rooms calendar items name in free text."""

from core.models import Field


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
