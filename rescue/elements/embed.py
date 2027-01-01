"""A map embeds the element types it uses (spec R8-2, D69): the type in the map file is the only
source of truth for scoring and for effects. An embedded type remembers where it came from
(``source``: ``library:<id>`` or ``stage:<id>``) and the hash of what it was (``hash``), so a
map can tell which of its types changed at the source. A stage type that is saved goes into the
stage's maps at once.

Pure functions on a map document (:mod:`rescue.maps.format`) and on type documents, plus the few
database reads and writes of the map pages, of saving a stage's type (:func:`update_stage_maps`) and
of re-scoring (the "Update this map's types too" step, :func:`updated_map_for_rescoring` and
:func:`save_updated_types`). A map with judged runs is locked: its types change only through that
audited re-score step. Every change of an embedded type goes through :func:`update_embedded`.
"""

from __future__ import annotations

import copy
import random
from collections import Counter

from django.db import transaction
from django.db.models import Q

from core.activity.audit import audit_context
from rescue.elements import options as element_options
from rescue.elements import schema
from rescue.maps import format as map_format
from rescue.maps.elements import LINE
from rescue.maps.maze_placement import default_attrs, has_wall, is_border
from rescue.maps.rings import rings_state
from rescue.models import RescueElementType, RescueMap, RescueRun


def ref(row: RescueElementType) -> str:
    """The ``source`` an embedded copy of ``row`` carries."""
    return f"{'library' if row.stage_id is None else 'stage'}:{row.pk}"


def embedded(row: RescueElementType) -> dict:
    """``row``'s type as a map embeds it: with its ``source`` and the ``hash`` of what it is now."""
    return schema.validate_type(
        {**row.document, "source": ref(row), "hash": schema.content_hash(row.document)}
    )


def embed(doc: dict, type_docs) -> dict:
    """``doc`` with each of ``type_docs`` embedded (a type of the same id is replaced), each carrying
    the hash of its content. The built-in types and a type of the other league are refused
    (:class:`schema.ElementTypeError`)."""
    types = {t["id"]: t for t in doc["types"]}
    for raw in type_docs:
        clean = schema.validate_type({**raw, "hash": schema.content_hash(raw)})
        if clean["id"] in schema.BUILTIN_TYPES:
            raise schema.ElementTypeError(f"{clean['name']} is built in; every map has it.")
        if clean["league"] not in ("", doc["league"]):
            raise schema.ElementTypeError(
                f"{clean['name']} is for Rescue {clean['league'].title()}, not for this map."
            )
        types[clean["id"]] = clean
    return {**doc, "types": list(types.values())}


def _link_text(link) -> str:
    if not link:
        return "not linked"
    values = ", ".join(f"{k} = {v}" for k, v in link["values"].items())
    return link["input"] + (f" ({values})" if values else "")


def type_changes(old: dict, new: dict) -> list[str]:
    """What differs between two versions of a type, as plain sentences (empty: the same type)."""
    out = []
    for key, label in (
        ("name", "Name"),
        ("placement", "Placement"),
        ("colour", "Colour"),
        ("role", "Role"),
        ("group", "Group"),
    ):
        if old.get(key) != new.get(key):
            out.append(f"{label}: {old.get(key) or 'none'} → {new.get(key) or 'none'}.")
    if old["icon"] != new["icon"]:
        out.append("The icon changed.")
    if old["link"] != new["link"]:
        out.append(f"Link: {_link_text(old['link'])} → {_link_text(new['link'])}.")
    for name in sorted(set(old["effects"]) | set(new["effects"])):
        was, now = bool(old["effects"].get(name)), bool(new["effects"].get(name))
        if was != now:
            out.append(
                f"{schema.EFFECTS.get(name, name)}: {'yes' if was else 'no'} → {'yes' if now else 'no'}."
            )
    if old.get("options") != new.get("options"):
        out.append("The options changed.")
    before, after = ({f["key"]: f for f in t["fields"]} for t in (old, new))
    for key in before.keys() - after.keys():
        out.append(f"The field {before[key]['label']} was removed.")
    for key in after.keys() - before.keys():
        out.append(f"The field {after[key]['label']} was added.")
    for key in before.keys() & after.keys():
        if before[key] != after[key]:
            out.append(f"The field {after[key]['label']} changed.")
    return out


def _same(embedded_type: dict, source: dict) -> bool:
    return schema.content_hash(embedded_type) == schema.content_hash(
        {**source, "id": embedded_type["id"]}
    )


def diff_embedded(doc: dict, sources: dict[str, dict]) -> list[dict]:
    """The embedded types of ``doc`` whose source changed: ``[{"id", "name", "source", "changes"}]``.
    ``sources`` maps a ``source`` to the type document there now (:func:`sources_of`); a type whose
    source is not in it (deleted, built in), or is a type of another id there (a file from another
    installation may carry any source), is left out."""
    return [
        {
            "id": t["id"],
            "name": t["name"],
            "source": t["source"],
            "changes": type_changes(t, {**sources[t["source"]], "id": t["id"]}),
        }
        for t in doc["types"]
        if t["source"] in sources
        and sources[t["source"]]["id"] == t["id"]
        and not _same(t, sources[t["source"]])
    ]


def _fit_place(doc: dict, elements: list[dict], element: dict, placement: str) -> None:
    """Give ``element`` the wall or corner its type's ``placement`` needs (and no other)."""
    key = placement if placement in ("wall", "corner") else None
    for other in ("wall", "corner"):
        if other != key:
            element.pop(other, None)
    if key is None or key in element:
        return
    used = Counter(e[key] for e in elements if e["tile"] == element["tile"] and key in e)
    spots = map_format.SIDES if key == "wall" else map_format.CORNERS

    def bare(side):
        """No wall there to sit on. A Line map's outer edge is none; a Maze field's is."""
        x, y, z = element["tile"]
        if doc["league"] == LINE and is_border(doc, x, y, z, side):
            return True
        return not has_wall(doc, x, y, z, side)

    # the least used one (a free one when there is one); for an edge, one with a wall first
    element[key] = min(spots, key=lambda s: (used[s], key == "wall" and bare(s)))


def _fit_values(element: dict, element_type: dict) -> None:
    """Replace each value of ``element`` that its type no longer takes by the field's first option or
    default, and mark it in ``reset`` for the Checks card."""
    defaults = default_attrs(element_type)
    for field in element_type["fields"]:
        key = field["key"]
        if key in element["attrs"] and map_format.attr_problem(field, element["attrs"][key]):
            value = defaults[key]
            if field["kind"] == "number":  # a default of 0 may lie above the field's maximum
                value = min(value, field.get("max", value))
            element["attrs"][key] = value
            element["reset"] = {**element.get("reset", {}), key: value}


def _fit_option(element: dict, element_type: dict, old_type: dict) -> None:
    """Give ``element`` an option its type has (the first, noted in ``reset`` with the name the gone
    one had in ``old_type``; a renamed or moved option keeps its id) and rings that give it."""
    options = element_type.get("options") or []
    if not options:
        element.pop("option", None)
        return
    if (gone := element.get("option")) not in [o["id"] for o in options]:
        element["option"] = options[0]["id"]
        element["reset"] = {**element.get("reset", {}), "option": element["option"]}
        if was := next((o["name"] for o in old_type.get("options") or () if o["id"] == gone), None):
            element["reset"]["option_was"] = was
    if (ring := element_options.ring_rule(element_type)) is None:
        return
    key, rule = ring
    option = element_options.option_of(element_type, element)
    if element_options.has_rings(option) and (
        rings_state(element["attrs"].get(key), rule) != option["name"]
    ):
        drawn = element_options.rings_of(element_type, option, random.Random(element["id"]))
        if drawn is not None:
            element["attrs"][key] = drawn


def update_embedded(doc: dict, type_id: str, source_doc: dict) -> dict:
    """``doc`` with its embedded type ``type_id`` replaced by ``source_doc`` (keeping the id and the
    source) and the elements of that type made to fit it, so the result is still a readable map.
    ``doc`` is not changed. This is the one conversion for a changed type.

    * A type now placed on a tile edge or in a corner: each element goes to a free edge (one with a
      wall first) or corner of its tile. A full tile: it shares the least used one, so no element is
      lost, and the Checks card reports the two as a Must fix.
    * A value the type no longer takes (a removed option, a narrower range, another kind): the field's
      first option or default, marked in the element's ``reset`` for the Checks card. The same for a
      removed option of the type (:func:`_fit_option`).

    A map with judged runs must only get here through the re-score step."""
    old = next((t for t in doc["types"] if t["id"] == type_id), None)
    if old is None:
        raise ValueError(f"The map has no type {type_id}.")
    new = schema.validate_type(
        {
            **source_doc,
            "id": type_id,  # the elements placed on the map keep naming this type
            "source": old["source"],
            "hash": schema.content_hash(source_doc),
        }
    )
    elements = copy.deepcopy(doc["elements"])
    for element in elements:
        if element["type"] == type_id:
            if new["placement"] != old["placement"]:
                _fit_place(doc, elements, element, new["placement"])
            _fit_values(element, new)
            _fit_option(element, new, old)
    return {
        **doc,
        "types": [new if t["id"] == type_id else t for t in doc["types"]],
        "elements": elements,
    }


def _own_refs(stage) -> dict[str, str]:
    """The ``source`` of each of ``stage``'s own types (of its league), by type id."""
    rows = RescueElementType.objects.filter(stage=stage, league=stage.stage_type)
    return {row.document["id"]: ref(row) for row in rows}


def _as_stage_types(doc: dict, own: dict[str, str]) -> dict:
    """``doc`` with each type that came from a stage or the library but has the id of one of the
    stage's own types (``own``, :func:`_own_refs`) taken to be that type: the palette shows it as
    such (Save As, an imported file)."""
    types = [
        {**t, "source": own[t["id"]]}
        if t["id"] in own and t["source"].startswith(("stage:", "library:"))
        else t
        for t in doc["types"]
    ]
    return {**doc, "types": types}


def _stored(map_row: RescueMap) -> dict:
    """The stored document of ``map_row``, its types as :func:`_as_stage_types` sees them."""
    return _as_stage_types(map_format.read(map_row.definition), _own_refs(map_row.stage))


def sources_of(doc: dict, stage) -> dict[str, dict]:
    """The type documents ``doc``'s embedded types come from now, by ``source``: site library rows
    and ``stage``'s own rows only (a file may name any id; another stage's rows stay unseen)."""
    wanted = {"library": set(), "stage": set()}
    for t in doc["types"]:
        kind, _, pk = t["source"].partition(":")
        if kind in wanted and pk.isdigit():
            wanted[kind].add(int(pk))
    rows = RescueElementType.objects.filter(
        Q(pk__in=wanted["library"], stage=None) | Q(pk__in=wanted["stage"], stage=stage)
    )
    return {ref(row): row.document for row in rows}


def map_diff(map_row: RescueMap) -> list[dict]:
    """:func:`diff_embedded` of a stored map against the rows its types came from (empty for a map
    that is not a readable document)."""
    try:
        doc = _stored(map_row)
    except map_format.MapFormatError:
        return []
    return diff_embedded(doc, sources_of(doc, map_row.stage))


def rescore_candidates(stage) -> list[dict]:
    """The locked maps of ``stage`` (judged runs) whose embedded types changed at their source:
    ``{"map", "changes"}``. Only these may take the "Update this map's types too" re-score step."""
    maps = RescueMap.objects.filter(
        stage=stage, runs__status__in=RescueRun.PLAYED_STATUSES
    ).distinct()
    found = [{"map": m, "changes": map_diff(m)} for m in maps]
    return [c for c in found if c["changes"]]


def _untouched(t: dict) -> bool:
    """A copy of a stage or library type that is still what it was taken as."""
    return t["source"].startswith(("stage:", "library:")) and t["hash"] == schema.content_hash(t)


def up_to_date(doc: dict, stage, *, stored: dict | None = None) -> dict:
    """``doc`` with each of ``stage``'s types that was saved since the map took its copy (its
    ``hash``) brought up to date; what the map itself changed in a copy stays otherwise. For a
    document about to be stored from somewhere else: a builder page, a draft, a file, a duplicate.

    ``stored``: what the map holds now, for a builder page. Its untouched copy of a type the stage
    no longer has wins over an older untouched one of the page, as no row brings that up to date."""
    own = _own_refs(stage)
    doc = _as_stage_types(doc, own)
    kept = {
        t["id"]: t
        for t in (stored["types"] if stored else [])
        if t["id"] not in own and _untouched(t)
    }
    for t in doc["types"]:
        new = kept.get(t["id"])
        if new is not None and _untouched(t) and t["hash"] != new["hash"]:
            doc = update_embedded(doc, t["id"], new)
    sources = sources_of(doc, stage)
    for t in doc["types"]:
        source = sources.get(t["source"])
        if (
            source is not None
            and source["id"] == t["id"]
            and t["source"].startswith("stage:")
            and t["hash"] != schema.content_hash(source)
        ):
            doc = update_embedded(doc, t["id"], source)
    return map_format.read(doc)


def _brought_up_to_date(doc: dict, sources: dict[str, dict]) -> tuple[dict, list[dict]]:
    """``doc`` with every embedded type that differs from its source updated, and the changes."""
    changes = diff_embedded(doc, sources)
    for change in changes:
        doc = update_embedded(doc, change["id"], sources[change["source"]])
    return map_format.read(doc), changes


def updated_map_for_rescoring(map_row: RescueMap) -> RescueMap:
    """``map_row`` as a map with its types brought up to date, in memory only (never saved): what
    ``rescore.plan(..., maps={map_row.pk: this})`` scores the map's runs against."""
    doc = _stored(map_row)
    clone = copy.copy(map_row)
    clone.definition, _changes = _brought_up_to_date(doc, sources_of(doc, map_row.stage))
    return clone


def _type_markers(changes: list[dict]) -> dict:
    return {"type_changes": [{"id": c["id"], "changes": c["changes"]} for c in changes]}


def save_updated_types(map_row: RescueMap, *, user, reason: str) -> list[dict]:
    """Write the brought up to date types into ``map_row`` (a locked map too: no element is added or
    removed; :func:`update_embedded` says what may move or be reset). A Ready map stays Ready: runs
    were judged on that field. One audit entry for the map
    carries the reason and the type changes. Returns the changes (empty: nothing to update, nothing
    written)."""
    doc = _stored(map_row)
    doc, changes = _brought_up_to_date(doc, sources_of(doc, map_row.stage))
    if changes:
        with audit_context(
            actor=user, additional_data={"reason": reason, **_type_markers(changes)}
        ):
            map_row.definition = doc
            map_row.save(update_fields=["definition", "updated_at"])
    return changes


def without_untouched_types(definition: dict) -> dict:
    """``definition`` with each untouched copy of a type cut to its id: what a builder page is
    compared by before it saves. A saved or deleted type alone then refuses no page, as saving
    brings the page's copy up to date (:func:`up_to_date`)."""
    types = [{"id": t["id"]} if _untouched(t) else t for t in definition["types"]]
    return {**definition, "types": types}


def _meaning_changed(old: dict, new: dict) -> bool:
    """A type placed on the map changed in more than how it is named and drawn, or the option a
    placement has gives other values now. A new or renamed option, and a new picture, change
    neither; the rings follow the options, and an element whose rings were redrawn differs anyway."""

    def meaning(t):
        looks = ("name", "group", "colour", "icon", "source", "hash", "options", "fields")
        fields = [f for f in t["fields"] if f["kind"] != "rings"]
        return {**{k: v for k, v in t.items() if k not in looks}, "fields": fields}

    def given(t, element):
        option = element_options.option_of(t, element)
        return option and (option["values"], option["none"])

    before = {t["id"]: t for t in old["types"]}
    after = {t["id"]: t for t in new["types"]}
    return any(
        meaning(before[i]) != meaning(after[i]) or given(before[i], e) != given(after[i], e)
        for e in old["elements"]
        for i in (e["type"],)
        if i in after
    )


@transaction.atomic
def update_stage_maps(stage, rows: list[RescueElementType]) -> int:
    """Put the stage types ``rows``, as they are now, into every map of ``stage`` that holds a copy
    of one (:func:`_as_stage_types`) and has no judged run; returns how many maps changed.

    A map whose elements had to move or lose a value is a Draft again (D95), and so is one with a
    placed type that changed in more than its looks (role, effects, link). A builder page opened
    before, or a restored draft, can still save unless elements moved, a value was reset, the map
    became a Draft or it had changed that type itself (:func:`without_untouched_types`)."""
    if not rows:
        return 0
    sources = {ref(row): row.document for row in rows}
    own = _own_refs(stage)
    maps = (
        RescueMap.objects.select_for_update()
        .filter(stage=stage)
        .exclude(runs__status__in=RescueRun.PLAYED_STATUSES)
        .order_by("pk")
    )
    count = 0
    for map_row in maps:
        try:
            doc = map_format.read(map_row.definition)
        except map_format.MapFormatError:
            continue
        updated, changes = _brought_up_to_date(_as_stage_types(doc, own), sources)
        if not changes:
            continue
        map_row.definition = updated
        fields = None  # elements moved or were reset: save() makes it a Draft
        if updated["elements"] == doc["elements"]:
            fields = ["definition", "updated_at"]
            if _meaning_changed(doc, updated):
                map_row.is_finished, map_row.course_check = False, {}
                fields += ["is_finished", "course_check"]
        with audit_context(additional_data=_type_markers(changes)):
            map_row.save(update_fields=fields)
        count += 1
    return count
