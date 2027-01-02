"""A Line stage's own tiles: copies of the site library, filtered by label.

A Line (or Line Entry) stage gets a copy of each library tile labelled with its default rule set's
name when it is made (:func:`load`); the label is kept on the stage's rules row (``tile_label``), and
the map builder's label filter starts on it. After that the stage's rules never pick or change a
tile, except that a link to an input they lack becomes none (:func:`clear_missing_links`) and the tile
asks to be relinked. Editing or deleting a copy touches no saved map (a map embeds its designs), the
library, another stage or another tournament. "Update from the site library" (:func:`plan`,
:func:`apply`) adds the library tiles the filter shows that the stage lacks and updates the copies
nobody edited here.

Loading or updating many tiles at once writes one Activity entry for the stage's rules row (the
bulk writes skip the per-row audit); a single edit of a tile is logged as the tile.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from auditlog.context import disable_auditlog
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from core.activity.audit import log_change, summarized
from core.i18n.catalogs import ENGLISH
from core.web.ui import tab_list
from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.maps.tile_library import library, sets
from rescue.models import RescueTileDesign
from rescue.rules.models import RescueStageRules

#: Why the bulk writes below skip the per-row entries (``core.activity.audit.summarized``).
SUMMARY_REASON = "loading or updating a stage's tiles, or a rule change, logs one summary entry"  # not translated
#: What a copy takes from its library tile; the links go through :func:`sets.link_attrs`.
COPIED = ("name", "kind", "role", "shapes", "edges", "paths")


def rows(stage):
    return RescueTileDesign.objects.filter(stage=stage)


def stage_label(stage) -> str:
    """The library label the stage loaded its tiles with: the Map tab's filter starts on it."""
    return (
        RescueStageRules.objects.filter(stage=stage).values_list("tile_label", flat=True).first()
        or ""
    )


def builder_tabs(stage, map_row, active: str) -> list[dict]:
    """The tab bar of a map builder page: Map (the editor), for a Line map Tile set, and Element
    types; ``active`` is the key of the one shown."""
    kwargs = {
        "slug": stage.league.tournament.slug,
        "abbrev": stage.league.abbrev,
        "pk": stage.pk,
        "map_pk": map_row.pk,
    }
    tabs = [("map", _("Map"), reverse("rescue:stage_map_editor", kwargs=kwargs))]
    if stage.stage_type == RESCUE_STAGE_TYPE_LINE:
        tabs.append(("tiles", _("Tile set"), reverse("rescue:map_tiles", kwargs=kwargs)))
    tabs.append(
        ("types", _("Element types"), reverse("rescue:stage_map_element_types", kwargs=kwargs))
    )
    return tab_list(active, tabs)


def labels_of(tiles) -> list[str]:
    """Every label the ``tiles`` carry, sorted."""
    return sorted({label for tile in tiles for label in tile.labels}, key=str.lower)


def with_labels(queryset, labels):
    """``queryset`` narrowed to the tiles carrying any of ``labels`` (none given: all of them)."""
    if not labels:
        return queryset
    wanted = set(labels)  # in Python: SQLite (the dev database) has no JSON contains lookup
    ids = [pk for pk, have in queryset.values_list("pk", "labels") if wanted.intersection(have)]
    return queryset.filter(pk__in=ids)


def layout_of(stage) -> dict | None:
    """The layout in force of the stage's rules, or None when it has none or it cannot be read
    (then no link can be checked, and every link stays)."""
    link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
    if link is None:
        return None
    try:
        return link.rule_set.effective_layout()
    except (
        Exception
    ):  # rules of a shape nothing can read (an old format, forged settings): no layout
        return None


def link_inputs(stage) -> list[dict]:
    """The inputs a tile of ``stage`` may link to: its current rules' (``{"id", "name"}``)."""
    link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
    if link is None or layout_of(stage) is None:  # no rules, or rules nothing can read
        return []
    return library.link_choices([link.rule_set])


def _lost(cleared) -> list[dict]:
    return [{"input": c.input, "count": c.count} for c in cleared]


def _merged(old: list[dict], new: list[dict]) -> list[dict]:
    seen = {link["input"] for link in new}
    return [*[link for link in old if link["input"] not in seen], *new]


def _from_site(tile: RescueTileDesign, site: RescueTileDesign, layout, taken: set[str]) -> None:
    """Put ``site``'s content on ``tile``: links the rules have are kept, the others become none and
    are remembered in ``lost_links``; the name is made free among ``taken`` (lower case)."""
    linked = sets.link_attrs(site, layout)
    for name in COPIED:
        setattr(tile, name, copy.deepcopy(getattr(site, name)))
    tile.name = library.unique_name(site.name, taken)
    taken.add(tile.name.lower())
    tile.links, tile.lost_links = linked.kept, _lost(linked.cleared)
    tile.source, tile.origin, tile.edited = site, site.pk, False
    tile.source_hash = library.content_hash(vars(site))


def _copy_of_site(site, stage, layout, taken) -> RescueTileDesign:
    tile = RescueTileDesign(stage=stage, labels=list(site.labels))
    _from_site(tile, site, layout, taken)
    return tile


def _taken(stage, *, excluding: RescueTileDesign | None = None) -> set[str]:
    found = rows(stage)
    if excluding is not None:
        found = found.exclude(pk=excluding.pk)
    return {name.lower() for name in found.values_list("name", flat=True)}


def summarize(stage, text: str, *, actor=None) -> None:
    """The one Activity entry of a bulk change of ``stage``'s tiles."""
    link = RescueStageRules.objects.filter(stage=stage).first()
    if link is not None:
        log_change(link, action=LogEntry.Action.UPDATE, actor=actor, changes={"tiles": ["", text]})


def load(stage, label: str, *, actor=None) -> int:
    """Copy each library tile labelled ``label`` that ``stage`` has no copy of yet (the caller keeps
    the label on the stage's rules: the filter the Map tab starts on). Writes one summary entry;
    returns how many tiles were copied."""
    sites = list(with_labels(library.library_rows(), [label]))
    made = _add(stage, sites)
    summarize(
        stage,
        f"{len(made)} tile{'s' if len(made) != 1 else ''} copied from the site library "
        f"({label}) when the stage was made",
        actor=actor,
    )
    return len(made)


def _add(stage, sites) -> list[RescueTileDesign]:
    layout = layout_of(stage)
    taken = _taken(stage)
    have = set(rows(stage).values_list("source_id", flat=True))
    made = [_copy_of_site(s, stage, layout, taken) for s in sites if s.pk not in have]
    with summarized(SUMMARY_REASON):
        return RescueTileDesign.objects.bulk_create(made)


def copy_stage(source_stage, stage, *, actor=None) -> int:
    """Give ``stage`` a copy of every tile of ``source_stage`` with its edits (a copied tournament
    keeps its stages' tiles), in place of what it holds. One summary entry; returns how many."""
    with disable_auditlog():
        replaced = rows(stage).delete()[0]
    fields = [
        f.attname
        for f in RescueTileDesign._meta.concrete_fields
        if f.attname not in ("id", "stage_id", "created_at", "updated_at")
        and not f.attname.startswith("bundled_")
    ]
    with summarized(SUMMARY_REASON):
        made = RescueTileDesign.objects.bulk_create(
            RescueTileDesign(stage=stage, **{f: copy.deepcopy(getattr(tile, f)) for f in fields})
            for tile in rows(source_stage)
        )
    summarize(
        stage,
        f"{len(made)} tile{'s' if len(made) != 1 else ''} copied with the stage "
        f"from {source_stage.league.tournament.name}"
        + (f" (they replace the {replaced} loaded when the stage was made)" if replaced else ""),
        actor=actor,
    )
    return len(made)


@dataclass
class Plan:
    """What "Update from the site library" would do for a filter: library tiles to add, copies to
    bring up to date, and newer copies kept because they were edited here."""

    add: list[RescueTileDesign] = field(default_factory=list)
    refresh: list[tuple[RescueTileDesign, RescueTileDesign]] = field(default_factory=list)
    kept: list[RescueTileDesign] = field(default_factory=list)
    #: How many of the added and updated tiles lost links to inputs the rules lack (set by :func:`apply`).
    lost: int = 0

    @property
    def changes(self) -> int:
        return len(self.add) + len(self.refresh)


def plan(stage, labels, kinds) -> Plan:
    """The plan for the library tiles of ``labels`` and ``kinds`` (empty: every one)."""
    sites = with_labels(library.library_rows(), labels)
    if kinds:
        sites = sites.filter(kind__in=kinds)
    copies = {t.source_id: t for t in rows(stage) if t.source_id}
    found = Plan()
    for site in sites:
        mine = copies.get(site.pk)
        if mine is None:
            found.add.append(site)
        elif library.content_hash(vars(site)) != mine.source_hash:
            if mine.edited:
                found.kept.append(mine)
            else:
                found.refresh.append((mine, site))
    return found


def _done_text(found: Plan) -> str:
    """What carrying out ``found`` did, without the full stop."""
    parts = [
        _("%(count)s added") % {"count": len(found.add)},
        _("%(count)s updated") % {"count": len(found.refresh)},
    ]
    if found.kept:
        parts.append(_("%(count)s kept with their edits") % {"count": len(found.kept)})
    text = ", ".join(parts)
    if found.lost:
        text += "; " + _("%(count)s lost links to inputs the rules lack") % {"count": found.lost}
    return text


def apply(stage, found: Plan, filter_text: str, *, actor=None) -> str:
    """Do ``found``: add the missing tiles, update the unedited copies (the edited keep their
    edits; labels stay the stage's). One summary entry; returns the sentence for the page."""
    layout = layout_of(stage)
    added = _add(stage, found.add)
    taken = _taken(stage)
    now = timezone.now()
    for tile, site in found.refresh:
        taken.discard(tile.name.lower())
        _from_site(tile, site, layout, taken)
        tile.updated_at = now
    fields = [*COPIED, "links", "lost_links", "source", "edited", "source_hash", "updated_at"]
    with summarized(SUMMARY_REASON):
        RescueTileDesign.objects.bulk_update([t for t, _site in found.refresh], fields)
    found.lost = sum(1 for t in [*added, *(t for t, _site in found.refresh)] if t.lost_links)
    with translation.override(ENGLISH):  # the log is English for everyone
        logged = _done_text(found)
    summarize(
        stage,
        f"Update from the site library ({filter_text}): {logged}",  # not translated
        actor=actor,
    )
    return _done_text(found) + "."


def update_one(tile: RescueTileDesign) -> None:
    """Replace ``tile``'s content with its library tile's, edits and all."""
    _from_site(tile, tile.source, layout_of(tile.stage), _taken(tile.stage, excluding=tile))
    tile.save()


def clear_missing_links(stage, *, actor=None) -> int:
    """Make every link of ``stage``'s tiles to an input its current rules lack none (remembered in
    ``lost_links``). Returns how many links; one summary entry when there were any."""
    layout = layout_of(stage)
    if layout is None:
        return 0
    changed, links = [], 0
    for tile in rows(stage).exclude(links=[]):
        linked = sets.link_attrs(tile, layout)
        if linked.cleared:
            tile.links = linked.kept
            tile.lost_links = _merged(tile.lost_links, _lost(linked.cleared))
            tile.updated_at = timezone.now()
            changed.append(tile)
            links += len(linked.cleared)
    if changed:
        with summarized(SUMMARY_REASON):
            RescueTileDesign.objects.bulk_update(changed, ["links", "lost_links", "updated_at"])
        summarize(
            stage,
            f"rules changed: {links} link{'s' if links != 1 else ''} on {len(changed)} "
            f"tile{'s' if len(changed) != 1 else ''} became none",
            actor=actor,
        )
    return links


def rules_saved(sender, instance, raw=False, **kwargs):
    """Every stage that scores with a saved rule set (or switched to one) re-checks its tiles'
    links against it."""
    if raw:
        return
    if isinstance(instance, RescueStageRules):
        stages = [instance.stage]
    else:
        stages = [link.stage for link in instance.stage_links.select_related("stage")]
    for stage in stages:
        clear_missing_links(stage)
