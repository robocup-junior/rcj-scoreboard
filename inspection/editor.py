"""The checklist editor: one form (name, photo slots and every item row) saved at once.

The page is two formsets, the robot photo slots and the item rows. Adding, reordering and
removing rows happen in the browser (``static/js/checklist_editor.js``); nothing reaches the
server until Save. A save changes only what changed, so the checklist's version
(``ChecklistTemplate.current_version``) moves on only when the content did, and inspections
already recorded keep the version they were made against.
"""

import math

from django import forms
from django.db import transaction
from django.forms import formset_factory
from django.utils.text import slugify

from core.concurrency import posted_token_matches, snapshot_token
from core.ids import parse_pk
from core.web.widgets import PickOne
from inspection import photo_slots as slots_lib
from inspection.checklists import _free_name
from inspection.models import ChecklistItem

CONTROL = {"class": "form-control form-control-sm"}

#: The kinds a new item can have; the others come only from the library.
ADDABLE_KINDS = (
    (ChecklistItem.Kind.BOOL, "Yes / no"),
    (ChecklistItem.Kind.NUMBER, "Number"),
    (ChecklistItem.Kind.NOTICE, "Notice for the team"),
)


def _item_key(checklist, label: str) -> str:
    """The key of a new item: the label as a slug, numbered when the checklist has it."""
    base = (slugify(label).replace("-", "_") or "item")[:50]
    taken = set(checklist.items.values_list("key", flat=True))
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


class ItemForm(forms.Form):
    """One row. An existing row (``pk`` set) keeps its kind; a new one picks it."""

    pk = forms.IntegerField(required=False, widget=forms.HiddenInput)
    position = forms.IntegerField(required=False, widget=forms.HiddenInput)
    label = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": "Item text"}),
    )
    kind = forms.ChoiceField(
        choices=ADDABLE_KINDS,
        initial=ChecklistItem.Kind.BOOL,
        required=False,
        widget=PickOne("Kind", submit=False),
    )
    rule = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": "Rule"}),
    )
    limit = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "style": "width:5rem", "aria-label": "Limit"}),
    )
    unit = forms.CharField(
        max_length=16,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "style": "width:3.5rem", "aria-label": "Unit"}),
    )
    active = forms.BooleanField(
        required=False, initial=True, widget=forms.CheckboxInput(attrs={"aria-label": "On"})
    )

    def has_changed(self):
        # Moving a row changes its position only; a new row nobody typed in (or that the page
        # dropped, which leaves a gap in the numbering) is no row.
        if not self["pk"].value():
            return any(
                (self[name].value() or "").strip() for name in ("label", "rule", "limit", "unit")
            )
        # A saved row's kind is fixed (shown as text, not posted).
        return bool(set(self.changed_data) - {"position", "kind"})

    def clean_label(self):
        label = " ".join((self.cleaned_data.get("label") or "").split())
        if not label:
            raise forms.ValidationError("Enter the text of the item.")
        return label

    def clean_limit(self):
        raw = self.cleaned_data["limit"]
        if not raw:
            return None
        try:
            limit = float(raw)
        except ValueError:
            limit = math.nan
        # "nan" and "1e999" are floats, but no JSON a version can store.
        if not math.isfinite(limit):
            raise forms.ValidationError("A limit is a number.")
        return limit

    def save_to(self, item) -> None:
        """Write the row to ``item``, only what its kind has."""
        data = self.cleaned_data
        item.label = data["label"]
        item.active = data["active"]
        if item.kind != ChecklistItem.Kind.NOTICE:
            item.rule = data["rule"]
        if item.kind in (ChecklistItem.Kind.NUMBER, ChecklistItem.Kind.BATTERY):
            item.unit, item.limit = data["unit"], data["limit"]
        item.save()


ItemFormSet = formset_factory(ItemForm, extra=0, can_delete=True, can_delete_extra=True)


class SlotForm(forms.Form):
    """One robot photo slot. A saved row (``key`` set) keeps its key when it is renamed, so the
    photos taken for it stay; a new row gets its key from the name on Save."""

    key = forms.CharField(required=False, widget=forms.HiddenInput)
    position = forms.IntegerField(required=False, widget=forms.HiddenInput)
    label = forms.CharField(
        max_length=slots_lib.LABEL_MAX,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": "Photo name"}),
    )
    required = forms.BooleanField(
        required=False, widget=forms.CheckboxInput(attrs={"aria-label": "Required"})
    )

    def has_changed(self):
        # Moving a row changes its position only; a new row nobody typed in is no row.
        if not self["key"].value():
            return bool((self["label"].value() or "").strip())
        return bool(set(self.changed_data) - {"position"})

    def clean_label(self):
        label = slots_lib.clean_label(self.cleaned_data.get("label"))
        if not label:
            raise forms.ValidationError("Enter the name of the photo.")
        if slots_lib.label_key(label) == slots_lib.OTHER:
            raise forms.ValidationError("Other photos is always there; choose another name.")
        return label


SlotFormSet = formset_factory(SlotForm, extra=0, can_delete=True, can_delete_extra=True)


class ChecklistEditor:
    """The editor of one checklist: its name and rows, unbound or from a POST."""

    def __init__(self, checklist, data=None):
        self.checklist = checklist
        self.items = list(checklist.items.order_by("position", "pk"))
        self.by_pk = {item.pk: item for item in self.items}
        initial = [
            {
                "pk": item.pk,
                "position": index,
                "label": item.label,
                "rule": item.rule,
                "limit": "" if item.limit is None else f"{item.limit:g}",
                "unit": item.unit,
                "active": item.active,
            }
            for index, item in enumerate(self.items)
        ]
        # Fingerprint the same rows the browser received, including inactive items.
        current = snapshot_token(
            checklist, [checklist.name, checklist.team_photo, checklist.photo_slots, initial]
        )
        self.token = current if data is None else data.get("token", "")
        self.conflict = data is not None and not posted_token_matches(current, data)
        self.formset = ItemFormSet(data, initial=initial, prefix="items")
        self.name = (data.get("name", "") if data is not None else checklist.name).strip()
        # An unticked box posts nothing, so a POST without it means off.
        self.team_photo = (
            data.get("team_photo") == "on" if data is not None else checklist.team_photo
        )
        self.slot_keys = {slot["key"] for slot in checklist.photo_slots}
        self.slot_formset = SlotFormSet(
            data,
            initial=[
                {
                    "key": slot["key"],
                    "position": index,
                    "label": slot["label"],
                    "required": slot["required"],
                }
                for index, slot in enumerate(checklist.photo_slots)
            ],
            prefix="slots",
        )
        self.name_error = ""
        for form in self.formset.forms:
            form.item = self.by_pk.get(self._pk(form))

    @staticmethod
    def _pk(form):
        raw = form["pk"].value()
        return parse_pk(raw)

    @staticmethod
    def _removed(form) -> bool:
        return bool(getattr(form, "cleaned_data", {}).get("DELETE"))

    def is_valid(self) -> bool:
        valid = self.formset.is_valid()
        if not self.name:
            self.name_error = "Give the checklist a name."
        elif self.name.lower() != self.checklist.name.lower():
            try:
                self.name = _free_name(self.checklist.tournament, self.name, self.checklist.sport)
            except ValueError as exc:
                self.name_error = str(exc)
        valid = self.slot_formset.is_valid() and valid
        valid = self._check_slots() and valid
        self.stale = False
        for form in self.formset.forms:
            pk = self._pk(form)
            if pk is not None and pk not in self.by_pk and not self._removed(form):
                self.stale = True
                valid = False
        return valid and not self.name_error and not self.stale and not self.conflict

    @transaction.atomic
    def save(self) -> None:
        checklist = self.checklist
        changed = []
        if self.name != checklist.name:
            checklist.name = self.name
            changed.append("name")
        if self.team_photo != checklist.team_photo:
            checklist.team_photo = self.team_photo
            changed.append("team_photo")
        slots = self._slot_list()
        if slots != checklist.photo_slots:
            checklist.photo_slots = slots
            changed.append("photo_slots")
        if changed:
            checklist.save(update_fields=changed)
        order = []
        for form in self._in_order(self.formset):
            item = self.by_pk.get(self._pk(form))
            if self._removed(form):
                if item is not None:
                    item.delete()
                continue
            if form.has_changed():
                if item is None:
                    item = ChecklistItem(
                        checklist=checklist,
                        key=_item_key(checklist, form.cleaned_data["label"]),
                        kind=form.cleaned_data["kind"] or ChecklistItem.Kind.BOOL,
                        position=len(order),
                    )
                form.save_to(item)
            elif item is None:  # an added row nobody typed in
                continue
            order.append(item)
        for position, item in enumerate(order):
            if item.position != position:
                item.position = position
                item.save(update_fields=["position"])

    @classmethod
    def _in_order(cls, formset) -> list:
        """The rows by the position posted; those without one last, as sent."""
        return sorted(formset.forms, key=cls._position)

    @staticmethod
    def _position(form) -> int:
        raw = form["position"].value()
        try:
            return int(raw)
        except TypeError, ValueError:
            return 10**6

    def _kept_slot_rows(self):
        """The slot rows that stay, in the order wanted: ``(posted key, cleaned data)``. A key
        the checklist does not have (a stale page, a tampered post) makes a new slot."""
        rows, used = [], set()
        for form in self._in_order(self.slot_formset):
            data = getattr(form, "cleaned_data", None)
            if not data or "label" not in data or self._removed(form):
                continue
            key = data.get("key") or ""
            if key not in self.slot_keys or key in used:
                key = ""
            used.add(key)
            rows.append((key, data))
        return rows

    def _check_slots(self) -> bool:
        """No two photos of one checklist share a name."""
        seen, valid = set(), True
        for form in self.slot_formset.forms:
            data = getattr(form, "cleaned_data", None)
            if not data or "label" not in data or self._removed(form):
                continue
            name = data["label"].lower()
            if name in seen:
                form.add_error("label", "Another photo has this name.")
                valid = False
            seen.add(name)
        return valid

    def _slot_list(self) -> list[dict]:
        rows = self._kept_slot_rows()
        taken = {key for key, _ in rows if key}
        slots = []
        for key, data in rows:
            if not key:
                key = slots_lib.new_key(data["label"], taken)
                taken.add(key)
            slots.append({"key": key, "label": data["label"], "required": data["required"]})
        return slots
