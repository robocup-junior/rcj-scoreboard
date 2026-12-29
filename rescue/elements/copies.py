"""A stage's copies of the element library (spec D60): each Line or Maze stage has its own types,
per group, editable by whoever may configure the league. Editing a copy never changes a map (maps
embed their types, R8-2). A copy remembers the library row it was given (``source_hash``) and
whether it was edited here (``edited``), like a stage's tile copies, so "Update from the site
library" brings up to date only the copies nobody edited."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field

from auditlog.context import disable_auditlog
from auditlog.models import LogEntry
from django.db import transaction
from django.utils import translation
from django.utils.translation import gettext as _

from core.activity.audit import log_change
from core.i18n.catalogs import ENGLISH
from rescue.elements import library
from rescue.elements.schema import content_hash, validate_type
from rescue.models import RescueElementType
from rescue.rules.models import RescueStageRules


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
    """A copy of the library that was edited in the stage."""
    return row.source_id is not None and row.edited


def library_newer(row: RescueElementType) -> bool:
    """A copy whose library row is not what the copy was last given."""
    return row.source_id is not None and content_hash(row.source.document) != row.source_hash


def _take(row: RescueElementType, doc: dict, site: RescueElementType | None) -> None:
    """Store ``doc`` in ``row`` as given by ``site`` (or as a type of the stage's own: ``None``)."""
    row.set_document(validate_type(doc))
    row.source = site
    row.source_hash = content_hash(site.document) if site else ""
    row.edited = False
    row.save()


def _preload_taken(stage):
    existing = list(rows(stage))
    taken_names: dict[str, set[str]] = {}
    taken_ids: set[str] = set()
    for r in existing:
        taken_names.setdefault(r.group, set()).add(r.name.lower())
        if r.document.get("id"):
            taken_ids.add(r.document["id"])
    return taken_names, taken_ids


def copy_one(
    site: RescueElementType,
    stage,
    *,
    taken_names: dict[str, set[str]] | None = None,
    taken_ids: set[str] | None = None,
) -> RescueElementType:
    """``site``'s type as a new copy in ``stage`` (``source`` the library row). The name is made
    free in the group and the id in the league, when the stage already uses them."""
    if taken_names is None:
        taken = rows(stage).filter(group=site.group).values_list("name", flat=True)
    else:
        taken = taken_names.setdefault(site.group, set())
    name = library.free_name(taken, site.name)
    doc = {**site.document, "name": name}
    id_taken = (
        doc["id"] in taken_ids
        if taken_ids is not None
        else any(r.document.get("id") == doc["id"] for r in rows(stage))
    )
    if id_taken:
        doc["id"] = library.free_id(doc["id"], site.league, stage)
    copy = RescueElementType(stage=stage)
    _take(copy, doc, site)
    if taken_names is not None:
        taken_names.setdefault(site.group, set()).add(name.lower())
    if taken_ids is not None:
        taken_ids.add(doc["id"])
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
    the copies it takes the library's newer version into (``refresh``) and the copies the library
    has moved on from but that were edited here (``kept``)."""

    add: list[RescueElementType] = field(default_factory=list)
    refresh: list[RescueElementType] = field(default_factory=list)
    kept: list[RescueElementType] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.add or self.refresh)

    def only(self, groups) -> Plan:
        """The part of the plan in the library's ``groups`` (``None``: all of it)."""
        if groups is None:
            return self
        keep = set(groups)
        return Plan(
            add=[r for r in self.add if r.group in keep],
            refresh=[r for r in self.refresh if r.source.group in keep],
            kept=[r for r in self.kept if r.source.group in keep],
        )


def plan(stage, groups=None) -> Plan:
    """The plan for ``stage`` over the library's ``groups`` (a collection of group names, filtered by
    :meth:`Plan.only`; ``None``: every group)."""
    have = {r.source_id: r for r in rows(stage) if r.source_id}
    found = Plan()
    for site in library.site_rows(stage.stage_type):
        copy = have.get(site.pk)
        if copy is None:
            found.add.append(site)
        elif library_newer(copy):
            (found.kept if changed_here(copy) else found.refresh).append(copy)
    return found.only(groups)


def _done_text(done: Plan) -> str:
    """What carrying out ``done`` did, without the full stop."""
    parts = [
        _("%(count)s added") % {"count": len(done.add)},
        _("%(count)s updated") % {"count": len(done.refresh)},
    ]
    if done.kept:
        parts.append(_("%(count)s kept with their edits") % {"count": len(done.kept)})
    return ", ".join(parts)


@transaction.atomic
def apply(stage, groups=None, *, actor=None, found: Plan | None = None, made: bool = False) -> str:
    """Carry out :func:`plan` (or ``found``, a plan the caller built): add the missing types and
    bring the unchanged copies up to date. A copy changed here keeps its edits. Writes one summary
    entry for the stage's rules (as the stage's tiles do) in place of one per type (a stage with no
    rules row logs per type); ``made``: the entry says the types were copied when the stage was
    made. Returns the sentence for the page."""
    done = found if found is not None else plan(stage, groups)
    link = RescueStageRules.objects.filter(stage=stage).first()
    # a stage with no rules row has nowhere to log the summary: its types log themselves
    with disable_auditlog() if link is not None else nullcontext():
        if done.add:
            taken_names, taken_ids = _preload_taken(stage)
            for site in done.add:
                copy_one(site, stage, taken_names=taken_names, taken_ids=taken_ids)
        for copy in done.refresh:
            update_from_library(copy)
    if link is not None and (done.add or done.refresh):
        with translation.override(ENGLISH):  # the log is English for everyone
            logged = _done_text(done)
        log_change(
            link,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes={
                "element types": [
                    "",
                    f"{len(done.add)} type{'s' if len(done.add) != 1 else ''} copied from the site "
                    "library when the stage was made"
                    if made
                    else f"Update from the site library: {logged}",  # not translated
                ]
            },
        )
    return _done_text(done) + "."


def copy_group(stage, group: str) -> list[RescueElementType]:
    """Copy every type of the library's ``group`` the stage has no copy of yet."""
    with transaction.atomic():
        to_add = plan(stage, {group}).add
        if not to_add:
            return []
        taken_names, taken_ids = _preload_taken(stage)
        return [
            copy_one(site, stage, taken_names=taken_names, taken_ids=taken_ids) for site in to_add
        ]


def provision(stage) -> int:
    """Give a stage that has no element types of its league yet a copy of every group of the
    library (loading the bundled library first on a new site). A host deletes what they don't use.
    Idempotent: a stage that has some keeps what it has. Returns how many were copied."""
    if stage.stage_type not in library.LEAGUES or rows(stage).exists():
        return 0
    library.ensure_loaded(stage.stage_type)
    found = plan(stage)
    apply(stage, found=found, made=True)
    return len(found.add)


def update_from_library(copy: RescueElementType) -> None:
    """Replace ``copy``'s type with its library row's current one (nothing is merged). The copy
    keeps its own id, which maps may embed, and gets a free name when the library's is taken."""
    if copy.source is None:
        raise ValueError("This type has no library original.")  # not translated
    doc = {**copy.source.document, "id": copy.document["id"]}
    taken = (
        rows(copy.stage)
        .filter(group=doc["group"])
        .exclude(pk=copy.pk)
        .values_list("name", flat=True)
    )
    doc["name"] = library.free_name(taken, doc["name"])
    _take(copy, doc, copy.source)
