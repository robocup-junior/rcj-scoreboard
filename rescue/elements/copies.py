"""A tournament's copies of the element library (spec D60): per league, by group, editable by whoever
may configure the league. Editing a copy never changes a map (maps embed their types, R8-2); "Update
from library" replaces a copy with its library row, like a rule set copy."""

from __future__ import annotations

from django.db import transaction

from rescue.elements import library
from rescue.elements.schema import validate_type
from rescue.models import RescueElementType


def rows(tournament, league: str):
    return RescueElementType.objects.filter(tournament=tournament, league=league).select_related(
        "source"
    )


def site_groups(league: str) -> list[dict]:
    """The library's groups of ``league``: ``{"group", "rows"}`` in name order."""
    groups: dict[str, list] = {}
    for row in library.site_rows(league):
        groups.setdefault(row.group, []).append(row)
    return [{"group": g, "rows": r} for g, r in groups.items()]


def copy_one(site: RescueElementType, tournament) -> RescueElementType:
    """``site``'s type as a new copy in ``tournament`` (``source`` the library row). The name is
    made free in the group and the id in the league, when this tournament already uses them."""
    taken = rows(tournament, site.league).filter(group=site.group).values_list("name", flat=True)
    doc = {**site.document, "name": library.free_name(taken, site.name)}
    if any(r.document.get("id") == doc["id"] for r in rows(tournament, site.league)):
        doc["id"] = library.free_id(doc["id"], site.league, tournament)
    copy = RescueElementType(tournament=tournament, source=site)
    copy.set_document(validate_type(doc))
    copy.save()
    return copy


@transaction.atomic
def copy_group(tournament, league: str, group: str) -> list[RescueElementType]:
    """Copy every type of the library's ``group`` the tournament has no copy of yet. Returns the
    new copies (empty: it had them all, or the group is not in the library)."""
    have = set(rows(tournament, league).values_list("source_id", flat=True))
    return [
        copy_one(site, tournament)
        for site in library.site_rows(league).filter(group=group)
        if site.pk not in have
    ]


def provision(tournament, league: str) -> int:
    """Give a tournament that has no element types of ``league`` yet a copy of every group of the
    library (loading the bundled library first on a new site). A host deletes what they don't use.
    Idempotent: a tournament that has some keeps what it has. Returns how many were copied."""
    if league not in library.LEAGUES or rows(tournament, league).exists():
        return 0
    library.ensure_loaded(league)
    return sum(len(copy_group(tournament, league, g["group"])) for g in site_groups(league))


def update_from_library(copy: RescueElementType) -> None:
    """Replace ``copy``'s type with its library row's current one (nothing is merged). The copy
    keeps its own id, which maps may embed, and gets a free name when the library's is taken."""
    if copy.source is None:
        raise ValueError("This type has no library original.")
    doc = {**copy.source.document, "id": copy.document["id"]}
    taken = (
        rows(copy.tournament, copy.league)
        .filter(group=doc["group"])
        .exclude(pk=copy.pk)
        .values_list("name", flat=True)
    )
    doc["name"] = library.free_name(taken, doc["name"])
    copy.set_document(validate_type(doc))
    copy.save()
