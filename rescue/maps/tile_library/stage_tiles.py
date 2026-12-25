"""A Line stage's own tiles: copies of the site library, filtered by label.

A Line (or Line Entry) stage gets a copy of each library tile labelled with its default rule set's
name when it is made (:func:`load`); the label is kept on the stage's rules row (``tile_label``), and
the map builder's label filter starts on it. After that the stage's rules never pick or change a
tile, except that a link to an input they lack becomes none (:func:`clear_missing_links`) and the tile
asks to be relinked. Editing or deleting a copy touches no saved map (a map embeds its designs), the
library, another stage or another tournament.

A change of many tiles at once writes one Activity entry for the stage's rules row (the bulk writes
skip the per-row audit); a single edit of a tile is logged as the tile.
"""

from __future__ import annotations

import copy

from auditlog.context import disable_auditlog
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import summarized
from core.web.ui import tab_list
from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.maps.tile_library import library, sets
from rescue.maps.tile_library.library import LIBRARY, lost, rule_inputs
from rescue.models import RescueTileDesign
from rescue.rules.models import RescueStageRules

#: Why the bulk writes below skip the per-row entries (``core.activity.audit.summarized``).
SUMMARY_REASON = "copying a stage's tiles, or a rule change, logs one summary entry"


def stage_label(stage) -> str:
    """The library label the stage loaded its tiles with: the Map tab's filter starts on it."""
    return (
        RescueStageRules.objects.filter(stage=stage).values_list("tile_label", flat=True).first()
        or ""
    )


def builder_title(stage, map_row) -> str:
    """The heading of a map builder page."""
    kind = "Line" if stage.stage_type == RESCUE_STAGE_TYPE_LINE else "Maze"
    return f"{map_row.name} · {kind} map builder"


def builder_tabs(stage, map_row, active: str) -> list[dict]:
    """The tab bar of a map builder page: Map (the editor), for a Line map Tile set, and Element
    types; ``active`` is the key of the one shown."""
    kwargs = {
        "slug": stage.league.tournament.slug,
        "abbrev": stage.league.abbrev,
        "pk": stage.pk,
        "map_pk": map_row.pk,
    }
    tabs = [("map", "Map", reverse("rescue:stage_map_editor", kwargs=kwargs))]
    if stage.stage_type == RESCUE_STAGE_TYPE_LINE:
        tabs.append(("tiles", "Tile set", reverse("rescue:map_tiles", kwargs=kwargs)))
    tabs.append(
        ("types", "Element types", reverse("rescue:stage_map_element_types", kwargs=kwargs))
    )
    return tab_list(active, tabs)


def labels_of(tiles) -> list[str]:
    """Every label the ``tiles`` carry, sorted."""
    return sorted({label for tile in tiles for label in tile.labels}, key=str.lower)


def with_labels(queryset, labels):
    """``queryset`` narrowed to the tiles carrying any of ``labels`` (none given: all of them)."""
    return queryset.filter(labels__has_any_keys=list(labels)) if labels else queryset


def link_inputs(stage) -> list[dict]:
    """The inputs a tile of ``stage`` may link to: its current rules' (``{"id", "name"}``)."""
    link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
    if link is None or rule_inputs(stage) is None:  # no rules, or rules nothing can read
        return []
    return library.link_choices([link.rule_set])


def _merged(old: list[dict], new: list[dict]) -> list[dict]:
    seen = {link["input"] for link in new}
    return [*[link for link in old if link["input"] not in seen], *new]


def load(stage, label: str) -> None:
    """Copy each library tile labelled ``label`` that ``stage`` has no copy of yet (the caller keeps
    the label on the stage's rules: the filter the Map tab starts on)."""
    LIBRARY.provision(stage, with_labels(LIBRARY.rows(), [label]), f" ({label})")


def copy_stage(source_stage, stage) -> None:
    """Give ``stage`` a copy of every tile of ``source_stage`` with its edits (a copied tournament
    keeps its stages' tiles), in place of what it holds. One summary entry."""
    with disable_auditlog():
        replaced, _ = LIBRARY.rows(stage).delete()
    fields = [
        f.attname
        for f in RescueTileDesign._meta.concrete_fields
        if f.attname not in ("id", "stage_id", "created_at", "updated_at")
        and not f.attname.startswith("bundled_")
    ]
    with summarized(SUMMARY_REASON):
        made = RescueTileDesign.objects.bulk_create(
            RescueTileDesign(stage=stage, **{f: copy.deepcopy(getattr(tile, f)) for f in fields})
            for tile in LIBRARY.rows(source_stage)
        )
    LIBRARY.summarize(
        stage,
        f"{len(made)} tile{'s' if len(made) != 1 else ''} copied with the stage "
        f"from {source_stage.league.tournament.name}"
        + (f" (they replace the {replaced} loaded when the stage was made)" if replaced else ""),
    )


def clear_missing_links(stage) -> None:
    """Make every link of ``stage``'s tiles to an input its current rules lack none (remembered in
    ``lost_links``). One summary entry when there were any."""
    inputs = rule_inputs(stage)
    if inputs is None:
        return
    changed, links = [], 0
    for tile in LIBRARY.rows(stage).exclude(links=[]):
        linked = sets.link_attrs(tile, inputs)
        if linked.cleared:
            tile.links = linked.kept
            tile.lost_links = _merged(tile.lost_links, lost(linked.cleared))
            tile.updated_at = timezone.now()
            changed.append(tile)
            links += len(linked.cleared)
    if changed:
        with summarized(SUMMARY_REASON):
            RescueTileDesign.objects.bulk_update(changed, ["links", "lost_links", "updated_at"])
        LIBRARY.summarize(
            stage,
            f"rules changed: {links} link{'s' if links != 1 else ''} on {len(changed)} "
            f"tile{'s' if len(changed) != 1 else ''} became none",
        )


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
