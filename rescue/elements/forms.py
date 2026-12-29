"""The element type form (spec D61 to D64): one form for the site library and a stage's types.

Three cards: Type (name, group), On the map (icon, colour, placement, with the type on an example
tile), In the rules (link to a rule set input with the values it fixes, role, effects, hand fields).
It builds the type document and :func:`rescue.elements.schema.validate_type` has the last word: what
the schema refuses is shown as a plain sentence at the top.

Call (what is offered, D102): the type's league is fixed, so an option that can never apply to it is
not on the form (:func:`rescue.elements.schema.effects_for`, :func:`roles_for`, the rings of
:data:`rescue.elements.schema.FIELD_SCOPE`); one that applies only on some placements is there but
off, with the reason, while the placement says otherwise (rescue_element_form.js).

Call (group): the group is the pick list of this league's groups in the same place (the site library,
or the stage's types) with a "New group..." row; picking it shows a text box, and its text
becomes the group. The group is plain text in the type, so a group exists as long as a type is in it.

Call (icon upload): a file is read by its content (:mod:`rescue.elements.icons_upload`: PNG or
sanitised SVG, at most 64 KB), whatever its name says; a chosen file replaces the icon. The page has
"No icon", the glyphs, the stored file (if any) as its own choice, and under them the characters box
and the button that opens the file box.

Call (role, D86): a Maze type may carry a role from :data:`rescue.elements.schema.ROLES`; the form
offers "No role" and each role as a button group. A Line type has no role field (Line has no element
roles) and keeps whatever its document says.

Call (hand fields): the ``rings`` kind (a cognitive target, the state read from five rings) is not
in the hand field editor's kinds; it is the tick "Cognitive target rings" in the link's values, on a
Maze type. A field of a kind this site does not know is kept as it is and shown read only.
"""

from __future__ import annotations

import json
import re

from django import forms
from django.db import IntegrityError, transaction

from core.concurrency import Stale, TokenFormMixin
from core.web.widgets import PickList
from rescue.elements import embed, icons, icons_upload, library
from rescue.elements.schema import (
    EFFECTS,
    FIELD_SCOPE,
    MAX_TEXT,
    PLACEMENTS,
    ROLES,
    ElementTypeError,
    content_hash,
    effects_for,
    for_league,
    roles_for,
    validate_type,
)
from rescue.elements.seeds import COGNITIVE_RINGS
from rescue.models import RescueElementType

#: The colours the form offers; a type that has another (a bundled one) keeps it as one more swatch.
SWATCHES = (
    ("#111827", "Black"),
    ("#6b7280", "Grey"),
    ("#b91c1c", "Red"),
    ("#c2410c", "Orange"),
    ("#a16207", "Amber"),
    ("#4d7c0f", "Lime"),
    ("#15803d", "Green"),
    ("#0f766e", "Teal"),
    ("#0e7490", "Cyan"),
    ("#2563eb", "Blue"),
    ("#7c3aed", "Purple"),
    ("#be185d", "Pink"),
)
PALETTE = tuple(hex_ for hex_, _name in SWATCHES)
PLACEMENT_LABELS = {
    "icon": "Icon in the middle of a tile",
    "fill": "Fills the whole tile",
    "wall": "On a tile edge",
    "corner": "In a corner of a tile",
}
HAND_KINDS = (("text", "Text"), ("number", "Number"), ("tick", "Yes / no"), ("choice", "Choice"))
RINGS_KEY = "rings"
#: The group pick list's value for "New group...": the text box next to it holds the name.
NEW_GROUP = "__new__"
#: The colour radio's value for the picker next to the swatches.
CUSTOM_COLOUR = "custom"
NAME_MAX = RescueElementType._meta.get_field("name").max_length


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "field"


def _hand_fields(raw: str) -> list[dict]:
    """The posted hand field rows (JSON) as fields; a row without a key gets one from its name."""
    try:
        rows = json.loads(raw or "[]")
    except json.JSONDecodeError:
        raise forms.ValidationError("The fields are not readable; add them again.") from None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise forms.ValidationError("The fields are not readable; add them again.")
    used = {f["key"] for f in rows if isinstance(f.get("key"), str)}
    fields = []
    for row in rows:
        if row.get("kind") not in dict(HAND_KINDS):  # a kind this site lacks: kept as it is
            fields.append(row)
            continue
        label = str(row.get("label") or "").strip()
        if not label:
            raise forms.ValidationError("Every field needs a name.")
        key = row.get("key")
        if not isinstance(key, str) or not key:
            base, key, n = _slug(label), _slug(label), 1
            while key in used:
                n += 1
                key = f"{base}_{n}"
            used.add(key)
        field = {
            "key": key,
            "label": label,
            "kind": row["kind"],
            "show_on_map": bool(row.get("show_on_map")),
        }
        if row["kind"] == "choice":
            options = row.get("options") or []
            if isinstance(options, str):
                options = options.splitlines()
            field["options"] = [o.strip() for o in options if isinstance(o, str) and o.strip()]
            if any(len(o) > MAX_TEXT for o in field["options"]):  # a map could not hold it
                raise forms.ValidationError(f"An option has at most {MAX_TEXT} characters.")
        elif row["kind"] == "number":  # the page has no boxes for the range: keep the stored one
            field |= {k: row[k] for k in ("min", "max") if row.get(k) is not None}
        fields.append(field)
    return fields


class ElementTypeForm(TokenFormMixin, forms.Form):
    """Create or edit ``row`` (a new :class:`RescueElementType` with ``league`` and, for a stage,
    ``stage`` set, or a stored one). ``save()`` writes it."""

    name = forms.CharField(
        max_length=NAME_MAX, widget=forms.TextInput(attrs={"class": "form-control"})
    )
    group = forms.CharField(
        max_length=NAME_MAX,
        required=False,
        widget=PickList(single=True, rows=6, label="Group", submit=False),
        help_text="Types of one group are copied and listed together, such as Maze victims 2027.",
    )
    group_new = forms.CharField(
        max_length=NAME_MAX,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Name of the new group"}
        ),
    )
    icon = forms.ChoiceField(required=False, widget=forms.RadioSelect)
    icon_file = forms.FileField(required=False, widget=forms.ClearableFileInput)
    icon_text = forms.CharField(
        max_length=3,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "style": "width:6rem",
                "placeholder": "e.g. CT",
            }
        ),
    )
    placement = forms.ChoiceField(
        choices=[(p, PLACEMENT_LABELS[p]) for p in PLACEMENTS], widget=forms.RadioSelect
    )
    role = forms.ChoiceField(
        required=False,
        widget=forms.RadioSelect,
        help_text="What the Maze algorithms read, set by the type. "
        + " ".join(f"{label}." for label in ROLES.values()),
    )
    colour = forms.CharField(max_length=7)
    colour_custom = forms.CharField(max_length=7, required=False)
    link_input = forms.ChoiceField(
        required=False,
        widget=PickList(single=True, rows=6, label="Link", submit=False),
        help_text="The rule set input a placement of this type feeds. Without one the type is "
        "only drawn on the map.",
    )
    cognitive_rings = forms.BooleanField(required=False, label="Cognitive target rings")
    fields_json = forms.CharField(required=False, widget=forms.HiddenInput)

    token_required = False  # only a page has one to send

    def __init__(self, row: RescueElementType, *args, **kwargs):
        self.instance = row  # what TokenFormMixin checks
        super().__init__(*args, **kwargs)
        self.row = row
        doc = row.document or {}
        self.doc = doc
        self.is_new = row.pk is None
        if self.is_new:
            self.fields["name"].widget.attrs["autofocus"] = True
        self.choices = library.link_choices(
            row.league, row.stage.league.tournament if row.stage_id else None
        )
        self.fields["icon"].choices = self._icon_choices(doc.get("icon"))
        self.fields["group"].widget.choices = self._group_choices()
        self.fields["link_input"].choices = self._link_choices(doc.get("link"))
        self.role_rows = roles_for(row.league)
        if self.role_rows:
            self.fields["role"].choices = self._role_choices(doc.get("role", ""))
        else:
            del self.fields["role"]
        if not for_league(FIELD_SCOPE, ["rings"], row.league, any_league=True):
            del self.fields["cognitive_rings"]
        self.effect_rows = effects_for(row.league)
        self.effect_names = [e["name"] for e in self.effect_rows]
        for e in self.effect_rows:
            self.fields[f"effect_{e['name']}"] = forms.BooleanField(
                required=False, label=e["label"]
            )
        self._link_value_fields(doc.get("link") or {})
        if not self.is_bound:
            self.initial = self._initial(doc)

    # -- what the form offers ------------------------------------------------------------------

    def _icon_choices(self, icon) -> list[tuple[str, str]]:
        choices = [
            ("", "No icon"),
            *icons.LABELS.items(),
            ("text", "Characters"),
            ("upload", "Upload a file"),
        ]
        if icon and self._is_custom(icon):
            choices.append(("keep", "Your file"))
        return choices

    @staticmethod
    def _is_custom(icon) -> bool:
        """An icon of the type that is none of the form's own: an uploaded svg or png."""
        return icon["kind"] == "png" or (
            icon["kind"] == "svg" and icons.key_of(icon["value"]) is None
        )

    def _role_choices(self, role: str) -> list[tuple[str, str]]:
        """No role, and each role of the league by its name (the words before the colon); a role this
        site does not know, stored in the type, stays offered so a save does not drop it."""
        known = [(r["name"], r["label"].split(":")[0]) for r in self.role_rows]
        return [("", "No role"), *known, *([(role, role)] if role and role not in ROLES else [])]

    @property
    def effect_fields(self) -> list[dict]:
        """:func:`~rescue.elements.schema.effects_for` with each effect's bound checkbox."""
        return [{**e, "field": self[f"effect_{e['name']}"]} for e in self.effect_rows]

    @property
    def role_options(self) -> list[dict]:
        """Each choice of the role field for the template: ``value``, ``label``, ``id``, ``checked``,
        ``placements`` and ``reason`` (empty: valid on any placement)."""
        scope = {r["name"]: r for r in self.role_rows}
        current = self["role"].value() or ""
        return [
            {
                "value": value,
                "label": label,
                "id": f"id_role_{n}",
                "checked": value == current,
                "placements": scope.get(value, {}).get("placements", ""),
                "reason": scope.get(value, {}).get("reason", ""),
            }
            for n, (value, label) in enumerate(self.fields["role"].choices)
        ]

    def _group_choices(self) -> list[tuple[str, str]]:
        names = RescueElementType.objects.filter(
            stage=self.row.stage, league=self.row.league
        ).values_list("group", flat=True)
        groups = sorted({g for g in names if g} | {self.doc.get("group", "")} - {""})
        return [("", "No group"), *[(g, g) for g in groups], (NEW_GROUP, "New group...")]

    def _link_choices(self, link) -> list[tuple[str, str]]:
        offered = [(c["id"], c["name"]) for c in self.choices]
        if link and link["input"] not in {i for i, _ in offered}:
            offered.append((link["input"], link["input"]))  # kept: the rules may lack it
        return [("", "No link (map only)"), *offered]

    def _link_value_fields(self, link: dict) -> None:
        """One button group per choice field of each input: Any, or one option the type fixes."""
        chosen = link.get("values") or {}
        self.link_groups = []
        for choice in self.choices:
            groups = []
            for field in choice["fields"]:
                options = list(field["options"])
                have = chosen.get(field["key"]) if link.get("input") == choice["id"] else None
                if have is not None and have not in dict(options):
                    options.append((have, str(have)))
                name = f"lv__{choice['id']}__{field['key']}"
                self.fields[name] = forms.ChoiceField(
                    required=False,
                    choices=[("", "Any"), *options],
                    widget=forms.RadioSelect,
                    label=field["label"],
                )
                groups.append(name)
            if groups:
                self.link_groups.append(
                    {"input": choice["id"], "name": choice["name"], "fields": groups}
                )

    def _initial(self, doc: dict) -> dict:
        icon = doc.get("icon")
        link = doc.get("link") or {}
        values = link.get("values") or {}
        colour = doc.get("colour", PALETTE[1])
        initial = {
            "name": doc.get("name", ""),
            "group": doc.get("group", ""),
            "placement": doc.get("placement", "icon"),
            "colour": colour if colour in PALETTE else CUSTOM_COLOUR,
            "colour_custom": colour,
            "role": doc.get("role", ""),
            "link_input": link.get("input", ""),
            "icon": "",
            "icon_text": "",
            "cognitive_rings": any(f["kind"] == "rings" for f in doc.get("fields", [])),
            "fields_json": json.dumps([f for f in doc.get("fields", []) if f["kind"] != "rings"]),
        }
        if icon:
            initial["icon"] = (
                "text"
                if icon["kind"] == "text"
                else "keep"
                if self._is_custom(icon)
                else icons.key_of(icon["value"])
            )
            initial["icon_text"] = icon["value"] if icon["kind"] == "text" else ""
        for name in self.effect_names:
            initial[f"effect_{name}"] = bool((doc.get("effects") or {}).get(name))
        for group in self.link_groups:
            for name in group["fields"]:
                key = name.rsplit("__", 1)[1]
                initial[name] = values.get(key, "") if link.get("input") == group["input"] else ""
        return initial

    @property
    def swatches(self) -> tuple:
        return SWATCHES

    @property
    def custom_colour(self) -> str:
        """The picker's value: the colour typed or stored as ``#rrggbb`` (a color input shows no other)."""
        value = (self["colour_custom"].value() or "").lower()
        if re.fullmatch(r"#[0-9a-f]{3}", value):
            value = "#" + "".join(c * 2 for c in value[1:])
        return value if re.fullmatch(r"#[0-9a-f]{6}", value) else PALETTE[1]

    # -- reading -------------------------------------------------------------------------------

    def _icon(self, data):
        if data.get("icon_file"):  # a chosen file wins over the buttons
            return data["icon_file"]
        choice = data.get("icon")
        if choice == "text":
            return {"kind": "text", "value": data["icon_text"]}
        if choice == "keep":
            return self.doc.get("icon")
        return {"kind": "svg", "value": icons.ICONS[choice]} if choice in icons.ICONS else None

    def _link(self, data):
        input_id = data.get("link_input")
        if not input_id:
            return None
        group = next((g for g in self.link_groups if g["input"] == input_id), None)
        offered = {n.rsplit("__", 1)[1] for n in (group["fields"] if group else ())}
        old = self.doc.get("link") or {}
        # Values of fields the form does not offer (the rules lack them now) stay as stored.
        values = {k: v for k, v in (old.get("values") or {}).items() if k not in offered}
        if old.get("input") != input_id:
            values = {}
        for name in group["fields"] if group else ():
            if data.get(name):
                values[name.rsplit("__", 1)[1]] = data[name]
        return {"input": input_id, "values": values}

    def _fields(self, data) -> list[dict]:
        stored = self.doc.get("fields", [])
        fields = _hand_fields(data.get("fields_json"))
        if data.get("cognitive_rings"):
            rings = next((f for f in stored if f["kind"] == "rings"), None) or {
                "key": RINGS_KEY,
                "label": "Rings",
                "kind": "rings",
                "rings": COGNITIVE_RINGS,
                "decides": "state",
            }
            fields.insert(0, rings)
        return fields

    def document(self) -> dict:
        """The type document the cleaned form says (not yet checked by the schema)."""
        data = self.cleaned_data
        row, old = self.row, self.doc
        league = row.league
        effects = {
            **{k: v for k, v in (old.get("effects") or {}).items() if k not in EFFECTS},
            **{name: bool(data.get(f"effect_{name}")) for name in self.effect_names},
        }
        return {
            "id": old.get("id") or library.free_id(data["name"], league, row.stage),
            "name": data["name"].strip(),
            "group": data["group"],
            "league": league,
            "icon": self._icon(data),
            "placement": data["placement"],
            "colour": data["colour_custom"] if data["colour"] == CUSTOM_COLOUR else data["colour"],
            "role": data["role"] if "role" in data else old.get("role", ""),
            "link": self._link(data),
            "effects": effects,
            "fields": self._fields(data),
        }

    def clean_icon_file(self):
        """The icon of the uploaded file (read by content), or None when there is no file."""
        upload = self.cleaned_data.get("icon_file")
        if not upload:
            return None
        try:
            return icons_upload.from_upload(upload.read(icons_upload.MAX_BYTES + 1))
        except icons_upload.IconError as error:
            raise forms.ValidationError(str(error)) from None

    def clean_fields_json(self):
        value = self.cleaned_data["fields_json"]
        _hand_fields(value)  # a readable list; the rest is checked with the document
        return value

    def version_conflict(self, current):
        return str(Stale(current))

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data.get("icon") == "text" and not data.get("icon_text"):
            self.add_error("icon_text", "Type the one to three characters of the icon.")
            return data
        if data.get("icon") == "upload" and not data.get("icon_file"):
            self.add_error("icon_file", "Choose an SVG or PNG file to upload.")
            return data
        data["group"] = (data.get("group") or "").strip()
        if data["group"] == NEW_GROUP:
            data["group"] = (data.get("group_new") or "").strip()
            if not data["group"]:
                self.add_error("group_new", "Type the name of the new group.")
                return data
        if data.get("effect_zone_entrance") and data.get("effect_zone_exit"):
            self.add_error(None, "A type is the zone's entrance or its exit, not both.")
            return data
        try:
            self.cleaned_doc = validate_type(self.document())
        except forms.ValidationError as error:
            self.add_error("fields_json", error)
        except ElementTypeError as error:
            self.add_error(None, str(error))
        else:
            taken = RescueElementType.objects.filter(
                stage=self.row.stage,
                league=self.cleaned_doc["league"],
                group=self.cleaned_doc["group"],
                name__iexact=self.cleaned_doc["name"],
            ).exclude(pk=self.row.pk)
            if taken.exists():
                self.add_error("name", "A type with this name is already in this group.")
        return data

    @transaction.atomic
    def save(self) -> RescueElementType:
        """Store the type; a stage's type also goes into its maps without judged runs."""
        self.row.set_document(self.cleaned_doc)
        if (
            self.row.pk
            and self.row.source_id
            and content_hash(self.cleaned_doc) != content_hash(self.doc)
        ):
            self.row.edited = True
        try:
            self.row.save()
        except IntegrityError:  # two saves of the same name at once
            self.add_error("name", "A type with this name is already in this group.")
            raise
        if self.row.stage_id:
            embed.update_stage_maps(self.row.stage, [self.row])
        return self.row
