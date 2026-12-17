"""A stage's copies of the element library (spec D60): each Line or Maze stage has its own types,
per group, editable by whoever may configure the league. Editing a copy never changes a map (maps
embed their types, R8-2). A copy remembers what the library gave it (``synced_hash``,
``library_hash``), so the stage can tell a copy changed here from one the library has moved on from,
and "Update from the site library" brings up to date only the copies nobody changed."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db import transaction

from rescue.elements import library
from rescue.elements.schema import content_hash, validate_type
from rescue.models import RescueElementType


def rows(stage):
    """``stage``'s own types (copies and types made there) of its league."""
    return RescueElementType.objects.filter(stage=stage, league=stage.stage_type).select_related(
        "source"
    )


def site_groups(league: str) -> list[dict]:
    """The library's groups of ``league``: ``{"group", "rows"}`` in name order."""
    groups: dict[str, list] = {}
    for row in library.site_rows(league):
        groups.setdefault(row.group, []).append(row)
    return [{"group": g, "rows": r} for g, r in groups.items()]


def changed_here(row: RescueElementType) -> bool:
    """A copy of the library that differs from what the library last gave it."""
    return row.source_id is not None and content_hash(row.document) != row.synced_hash


def library_newer(row: RescueElementType) -> bool:
    """A copy whose library row is not what the copy was last given."""
    return row.source_id is not None and content_hash(row.source.document) != row.library_hash


def _take(row: RescueElementType, doc: dict, site: RescueElementType | None) -> None:
    """Store ``doc`` in ``row`` as given by ``site`` (or as a type of the stage's own: ``None``)."""
    row.set_document(validate_type(doc))
    row.source = site
    row.synced_hash = content_hash(row.document) if site else ""
    row.library_hash = content_hash(site.document) if site else ""
    row.save()


def copy_one(site: RescueElementType, stage) -> RescueElementType:
    """``site``'s type as a new copy in ``stage`` (``source`` the library row). The name is made
    free in the group and the id in the league, when the stage already uses them."""
    taken = rows(stage).filter(group=site.group).values_list("name", flat=True)
    doc = {**site.document, "name": library.free_name(taken, site.name)}
    if any(r.document.get("id") == doc["id"] for r in rows(stage)):
        doc["id"] = library.free_id(doc["id"], site.league, stage)
    copy = RescueElementType(stage=stage)
    _take(copy, doc, site)
    return copy


def duplicate(row: RescueElementType) -> RescueElementType:
    """A new type of the stage's own from ``row``: a free name and id, no library original."""
    taken = rows(row.stage).filter(group=row.group).values_list("name", flat=True)
    doc = {
        **row.document,
        "name": library.free_name(taken, row.name),
        "id": library.free_id(row.document["id"], row.league, row.stage),
    }
    copy = RescueElementType(stage=row.stage)
    _take(copy, doc, None)
    return copy


@dataclass
class Plan:
    """What "Update from the site library" does: the library types the stage has no copy of (``add``),
    the copies it takes the library's newer version into (``update``) and the copies the library
    has moved on from but that were changed here (``keep``)."""

    add: list[RescueElementType] = field(default_factory=list)
    update: list[RescueElementType] = field(default_factory=list)
    keep: list[RescueElementType] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.add or self.update)


def plan(stage, groups=None) -> Plan:
    """The plan for ``stage`` over the library's ``groups`` (a collection of group names; ``None``:
    every group)."""
    have = {r.source_id: r for r in rows(stage) if r.source_id}
    found = Plan()
    for site in library.site_rows(stage.stage_type):
        if groups is not None and site.group not in groups:
            continue
        copy = have.get(site.pk)
        if copy is None:
            found.add.append(site)
        elif library_newer(copy):
            (found.keep if changed_here(copy) else found.update).append(copy)
    return found


@transaction.atomic
def apply(stage, groups=None) -> Plan:
    """Carry out :func:`plan`: add the missing types and bring the unchanged copies up to date. A
    copy changed here keeps its edits. Returns the plan."""
    done = plan(stage, groups)
    for site in done.add:
        copy_one(site, stage)
    for copy in done.update:
        update_from_library(copy)
    return done


def copy_group(stage, group: str) -> list[RescueElementType]:
    """Copy every type of the library's ``group`` the stage has no copy of yet. Returns the new
    copies (empty: it had them all, or the group is not in the library)."""
    with transaction.atomic():
        return [copy_one(site, stage) for site in plan(stage, {group}).add]


def provision(stage) -> int:
    """Give a stage that has no element types of its league yet a copy of every group of the
    library (loading the bundled library first on a new site). A host deletes what they don't use.
    Idempotent: a stage that has some keeps what it has. Returns how many were copied."""
    if stage.stage_type not in library.LEAGUES or rows(stage).exists():
        return 0
    library.ensure_loaded(stage.stage_type)
    return len(apply(stage).add)


def update_from_library(copy: RescueElementType) -> None:
    """Replace ``copy``'s type with its library row's current one (nothing is merged). The copy
    keeps its own id, which maps may embed, and gets a free name when the library's is taken."""
    if copy.source is None:
        raise ValueError("This type has no library original.")
    doc = {**copy.source.document, "id": copy.document["id"]}
    taken = (
        rows(copy.stage)
        .filter(group=doc["group"])
        .exclude(pk=copy.pk)
        .values_list("name", flat=True)
    )
    doc["name"] = library.free_name(taken, doc["name"])
    _take(copy, doc, copy.source)
