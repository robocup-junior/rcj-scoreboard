"""The element type form (spec D61 to D64): one form for the site library and a stage's types.

Three cards: Type (name, group), On the map (icon, colour, placement, with the type on an example
tile), In the rules (link to a rule set input with the victim type it fixes and its options, role,
effects, and Line's "How many").
It builds the type document and :func:`rescue.elements.schema.validate_type` has the last word: what
the schema refuses is shown as a plain sentence at the top.

Call (what is offered, D102): the type's league is fixed, so an option that can never apply to it is
not on the form (:func:`rescue.elements.schema.effects_for`, :func:`roles_for`); one that applies only
on some placements is there but off, with the reason, while the placement says otherwise
(rescue_element_form.js).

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

Call (options, shape 57): a Maze type linked to a List input has a table of options, kept as one
hidden JSON input the page's script draws (and an upload per row, ``option_file_<id>``). A row gives
the list's choice fields other than the victim type, which the type fixes, or says "No victim"; its
icon is one of the site's, characters, an upload or the rings of a cognitive target. The rings field
comes and goes with the rows that use it. Fields of a type the form does not edit (rows the rules
lack, hand fields of older types) stay as stored.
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
    PLACEMENTS,
    ROLES,
    ElementTypeError,
    content_hash,
    effects_for,
    roles_for,
    validate_type,
)
from rescue.elements.seeds import COGNITIVE_RINGS, COUNT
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
RINGS_KEY = "rings"
#: The link value the type fixes (a victim's type); the list's other choice fields are its options'.
TYPE_KEY = "type"
#: The ring totals an option with rings may stand for.
RING_SUMS = (2, 1, 0, "other")
#: The group pick list's value for "New group...": the text box next to it holds the name.
NEW_GROUP = "__new__"
#: The colour radio's value for the picker next to the swatches.
CUSTOM_COLOUR = "custom"
NAME_MAX = RescueElementType._meta.get_field("name").max_length


def _rows(raw: str) -> list[dict]:
    """The posted option rows (JSON)."""
    try:
        rows = json.loads(raw or "[]")
    except json.JSONDecodeError:
        rows = None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise forms.ValidationError("The options are not readable; add them again.")
    return rows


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
    counted = forms.BooleanField(required=False, label="How many")
    options_json = forms.CharField(required=False, widget=forms.HiddenInput)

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
        if row.league != "line":
            del self.fields["counted"]
        if row.league != "maze":
            del self.fields["options_json"]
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
        """One button group per input that has a victim type: the type fixes one."""
        chosen = link.get("values") or {}
        self.link_groups = []
        for choice in self.choices:
            for field in choice["fields"]:
                if field["key"] != TYPE_KEY:
                    continue
                options = list(field["options"])
                have = chosen.get(TYPE_KEY) if link.get("input") == choice["id"] else None
                if have is not None and have not in dict(options):
                    options.append((have, str(have)))
                name = f"lv__{choice['id']}__{TYPE_KEY}"
                self.fields[name] = forms.ChoiceField(
                    required=False, choices=options, widget=forms.RadioSelect, label=field["label"]
                )
                self.link_groups.append(
                    {"input": choice["id"], "name": choice["name"], "fields": [name]}
                )

    def _columns(self, choice: dict) -> list[dict]:
        """The choice fields of a list input that its options give, each with what the rules list and
        what a stored option holds."""
        columns = []
        for field in choice["fields"]:
            if field["key"] == TYPE_KEY:
                continue
            offered = dict(field["options"])
            for option in self.doc.get("options") or ():
                if (have := option["values"].get(field["key"])) is not None:
                    offered.setdefault(have, have)
            columns.append(
                {"key": field["key"], "label": field["label"], "choices": list(offered.items())}
            )
        return columns

    @property
    def option_table(self) -> dict | None:
        """What the page's script needs to draw the options: the list inputs with their columns, the
        site's icons and the stored uploaded ones."""
        if "options_json" not in self.fields:
            return None
        colour = self.doc.get("colour", PALETTE[1])
        return {
            "inputs": {c["id"]: self._columns(c) for c in self.choices if c["list"]},
            "rings": next(
                (f["rings"] for f in self.doc.get("fields", []) if f["kind"] == "rings"),
                COGNITIVE_RINGS,
            ),
            "icons": [
                {
                    "key": key,
                    "label": icons.LABELS[key],
                    "src": icons.data_uri({"kind": "svg", "value": svg}, colour),
                }
                for key, svg in icons.ICONS.items()
            ],
            "kept": {
                o["id"]: icons.data_uri(o["icon"], colour)
                for o in self.doc.get("options") or ()
                if o["icon"] and self._is_custom(o["icon"])
            },
        }

    def _option_row(self, option: dict) -> dict:
        """A stored option as the script's row."""
        icon = option["icon"] or {}
        kind = icon.get("kind", "")
        shown = kind
        if kind in ("svg", "png"):
            shown = "keep" if self._is_custom(icon) else icons.key_of(icon["value"])
        return {
            "id": option["id"],
            "name": option["name"],
            "values": option["values"],
            "none": option["none"],
            "shown": shown,
            "text": icon.get("value", "") if kind == "text" else "",
            "sum": icon.get("sum", "other"),
        }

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
            "counted": any(f["key"] == COUNT["key"] for f in doc.get("fields", [])),
            "options_json": json.dumps([self._option_row(o) for o in doc.get("options") or ()]),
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
                # a stored "Any" has none picked, so a save asks; a newly linked input has its first
                initial[name] = (
                    values.get(TYPE_KEY)
                    if link.get("input") == group["input"]
                    else self.fields[name].choices[0][0]
                )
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

    def _choice(self, input_id):
        return next((c for c in self.choices if c["id"] == input_id), None)

    def _link(self, data):
        input_id = data.get("link_input")
        if not input_id:
            return None
        choice = self._choice(input_id)
        offered = {f["key"] for f in choice["fields"]} if choice else set()
        old = self.doc.get("link") or {}
        # Values of fields the form does not offer (the rules lack them now) stay as stored.
        values = {k: v for k, v in (old.get("values") or {}).items() if k not in offered}
        if old.get("input") != input_id:
            values = {}
        if fixed := data.get(f"lv__{input_id}__{TYPE_KEY}"):
            values[TYPE_KEY] = fixed
        return {"input": input_id, "values": values}

    def _options(self, data) -> list[dict]:
        if "options_json" not in self.fields:
            return []
        input_id = data.get("link_input")
        choice = self._choice(input_id)
        if choice is None:  # the rules lack the input now: its options stay while the link does
            same = input_id and (self.doc.get("link") or {}).get("input") == input_id
            return self.doc.get("options", []) if same else []
        if not choice["list"]:
            return []
        columns = self._columns(choice)
        stored = {o["id"]: o for o in self.doc.get("options") or ()}
        found = [self._option(row, columns, stored) for row in _rows(data.get("options_json"))]
        if columns and not found:
            raise forms.ValidationError("Add at least one option.")
        return found

    def _option(self, row: dict, columns: list[dict], stored: dict) -> dict:
        name = str(row.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Every option needs a name.")
        id_ = str(row.get("id") or "")
        old = stored.get(id_) or {}
        offered = {c["key"] for c in columns}
        values = {k: v for k, v in (old.get("values") or {}).items() if k not in offered}
        given = row.get("values") if isinstance(row.get("values"), dict) else {}
        none = bool(row.get("none"))
        if not none:
            values |= {k: str(given[k]) for k in offered if given.get(k)}
        return {
            "id": id_,
            "name": name,
            "values": values,
            "none": none,
            "icon": self._option_icon(row, name, self.files.get(f"option_file_{id_}"), old),
        }

    def _option_icon(self, row: dict, name: str, upload, old: dict):
        shown = row.get("shown")
        if upload:
            try:
                return icons_upload.from_upload(upload.read(icons_upload.MAX_BYTES + 1))
            except icons_upload.IconError as error:
                raise forms.ValidationError(f"{name}: {error}") from None
        if shown == "keep" and old.get("icon"):
            return old["icon"]
        if shown == "text":
            text = str(row.get("text") or "").strip()
            if not 0 < len(text) <= 3:
                raise forms.ValidationError(f"{name}: type one to three characters.")
            return {"kind": "text", "value": text}
        if shown == "rings":
            total = str(row.get("sum"))
            total = next((s for s in RING_SUMS if str(s) == total), None)
            if total is None:
                raise forms.ValidationError(f"{name}: pick the ring total.")
            return {"kind": "rings", "sum": total}
        if shown in icons.ICONS:
            return {"kind": "svg", "value": icons.ICONS[shown]}
        if shown:
            raise forms.ValidationError(f"{name}: choose an SVG or PNG file to upload.")
        return None

    def _fields(self, data, options: list[dict]) -> list[dict]:
        stored = self.doc.get("fields", [])
        counted = self.row.league == "line"
        fields = [
            f for f in stored if f["kind"] != "rings" and not (counted and f["key"] == COUNT["key"])
        ]
        if data.get("counted"):  # the stored one keeps its range
            fields.insert(0, next((f for f in stored if f["key"] == COUNT["key"]), COUNT))
        if any((o["icon"] or {}).get("kind") == "rings" for o in options):
            rings = next((f for f in stored if f["kind"] == "rings"), None) or {
                "key": RINGS_KEY,
                "label": "Rings",
                "kind": "rings",
                "rings": COGNITIVE_RINGS,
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
        options = self._options(data)
        return {
            "options": options,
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
            "fields": self._fields(data, options),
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
        group = next((g for g in self.link_groups if g["input"] == data.get("link_input")), None)
        if group and not data.get(group["fields"][0]):
            self.add_error(group["fields"][0], "Pick the victim type.")
            return data
        if data.get("effect_zone_entrance") and data.get("effect_zone_exit"):
            self.add_error(None, "A type is the zone's entrance or its exit, not both.")
            return data
        try:
            self.cleaned_doc = validate_type(self.document())
        except forms.ValidationError as error:
            self.add_error("options_json", error)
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
        # a stage's copy or a library type: "Update from the library" and the loading of the
        # bundled types leave a changed one alone
        if (
            self.row.pk
            and (self.row.source_id or not self.row.stage_id)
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
