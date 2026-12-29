"""A map embeds the element types it uses (spec R8-2, D69): the type in the map file is the only
source of truth for scoring and for effects. An embedded type remembers where it came from
(``source``: ``library:<id>`` or ``stage:<id>``) and the hash of what it was (``hash``), so a
map can list which of its types changed at the source and take the new version once the host
confirms.

Pure functions on a map document (:mod:`rescue.maps.format`) and on type documents, plus the few
database reads and writes of the map pages and of re-scoring (the "Update this map's types too" step,
:func:`updated_map_for_rescoring` and :func:`save_updated_types`). A map with judged runs is locked: its
types change only through that audited re-score step, never through :func:`update_embedded`.
"""

from __future__ import annotations

import copy

from django.db.models import Q
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from core.activity.audit import audit_context
from core.i18n.catalogs import ENGLISH
from rescue.elements import schema
from rescue.maps import format as map_format
from rescue.models import RescueElementType, RescueMap, RescueRun


class MapLocked(Exception):
    """The map has judged runs: its types change only through the re-score step."""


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
        return _("not linked")
    values = ", ".join(f"{k} = {v}" for k, v in link["values"].items())
    return link["input"] + (f" ({values})" if values else "")


def _yes_no(on: bool) -> str:
    return pgettext("recorded answer", "yes") if on else pgettext("recorded answer", "no")


def _shown(key: str, value) -> str:
    """A field of a type, as its form names it."""
    if key == "placement" and value in schema.PLACEMENT_LABELS:
        return str(schema.PLACEMENT_LABELS[value])
    if key == "role" and value in schema.ROLE_TITLES:
        title = schema.ROLE_TITLES[value]
        return _(title)
    return value or _("none")


def type_changes(old: dict, new: dict) -> list[str]:
    """What differs between two versions of a type, as plain sentences (empty: the same type)."""
    out = []
    for key, label in (
        ("name", _("Name")),
        ("placement", _("Placement")),
        ("colour", _("Colour")),
        ("role", pgettext("element type", "Role")),
        ("group", _("Group")),
    ):
        if old.get(key) != new.get(key):
            was, now = (_shown(key, version.get(key)) for version in (old, new))
            out.append(f"{label}: {was} → {now}.")
    if old["icon"] != new["icon"]:
        out.append(_("The icon changed."))
    if old["link"] != new["link"]:
        label = pgettext("to the rules", "Link")
        out.append(f"{label}: {_link_text(old['link'])} → {_link_text(new['link'])}.")
    for name in sorted(set(old["effects"]) | set(new["effects"])):
        was, now = bool(old["effects"].get(name)), bool(new["effects"].get(name))
        if was != now:
            label = schema.EFFECTS.get(name)
            label = _(label) if label else name
            out.append(f"{label}: {_yes_no(was)} → {_yes_no(now)}.")
    before, after = ({f["key"]: f for f in t["fields"]} for t in (old, new))
    for key in before.keys() - after.keys():
        out.append(_("The field %(name)s was removed.") % {"name": before[key]["label"]})
    for key in after.keys() - before.keys():
        out.append(_("The field %(name)s was added.") % {"name": after[key]["label"]})
    for key in before.keys() & after.keys():
        if before[key] != after[key]:
            out.append(_("The field %(name)s changed.") % {"name": after[key]["label"]})
    return out


def _same(embedded_type: dict, source: dict) -> bool:
    return schema.content_hash(embedded_type) == schema.content_hash(
        {**source, "id": embedded_type["id"]}
    )


def diff_embedded(doc: dict, sources: dict[str, dict]) -> list[dict]:
    """The embedded types of ``doc`` whose source changed: ``[{"id", "name", "source", "changes"}]``.
    ``sources`` maps a ``source`` to the type document there now (:func:`sources_of`); a type whose
    source is not in it (deleted, built in) is left out."""
    return [
        {
            "id": t["id"],
            "name": t["name"],
            "source": t["source"],
            "changes": type_changes(t, {**sources[t["source"]], "id": t["id"]}),
        }
        for t in doc["types"]
        if t["source"] in sources and not _same(t, sources[t["source"]])
    ]


def _replaced(doc: dict, type_id: str, source_doc: dict) -> dict:
    old = next((t for t in doc["types"] if t["id"] == type_id), None)
    if old is None:
        raise ValueError(f"The map has no type {type_id}.")  # not translated
    new = schema.validate_type(
        {
            **source_doc,
            "id": type_id,  # the elements placed on the map keep naming this type
            "source": old["source"],
            "hash": schema.content_hash(source_doc),
        }
    )
    return {**doc, "types": [new if t["id"] == type_id else t for t in doc["types"]]}


def update_embedded(doc: dict, type_id: str, source_doc: dict, *, locked: bool = False) -> dict:
    """``doc`` with its embedded type ``type_id`` replaced by ``source_doc`` (keeping the id and the
    source). A ``locked`` map (judged runs) raises :class:`MapLocked`: duplicate it, or re-score."""
    if locked:
        raise MapLocked(
            _("This map has judged runs: its types change only when you re-score them.")
        )
    return _replaced(doc, type_id, source_doc)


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
        doc = map_format.read(map_row.definition)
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


def _brought_up_to_date(map_row: RescueMap) -> tuple[dict, list[dict]]:
    doc = map_format.read(map_row.definition)
    sources = sources_of(doc, map_row.stage)
    changes = diff_embedded(doc, sources)
    for change in changes:
        doc = _replaced(doc, change["id"], sources[change["source"]])
    return map_format.read(doc), changes


def updated_map_for_rescoring(map_row: RescueMap) -> RescueMap:
    """``map_row`` as a map with its types brought up to date, in memory only (never saved): what
    ``rescore.plan(..., maps={map_row.pk: this})`` scores the map's runs against."""
    doc, _changes = _brought_up_to_date(map_row)
    clone = copy.copy(map_row)
    clone.definition = doc
    return clone


def save_updated_types(map_row: RescueMap, *, user, reason: str) -> list[dict]:
    """Write the brought up to date types into ``map_row`` (a locked map too: geometry and elements
    are untouched). One audit entry for the map carries the reason and the type changes. Returns the
    changes (empty: nothing to update, nothing written)."""
    with translation.override(ENGLISH):  # the audit entry is English for everyone
        doc, changes = _brought_up_to_date(map_row)
    if changes:
        with audit_context(
            actor=user,
            additional_data={
                "reason": reason,
                "type_changes": [{"id": c["id"], "changes": c["changes"]} for c in changes],
            },
        ):
            map_row.definition = doc
            map_row.save(update_fields=["definition", "updated_at"])
    return changes
