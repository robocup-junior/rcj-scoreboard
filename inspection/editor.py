"""The checklist editor: one form (name, photo slots and every item row) saved at once.

The page is two formsets, the robot photo slots and the item rows. Adding, reordering and
removing rows happen in the browser (``static/js/checklist_editor.js``); nothing reaches the
server until Save. A save changes only what changed, so the checklist's version
(``ChecklistTemplate.current_version``) moves on only when the content did, and inspections
already recorded keep the version they were made against.
"""

from django import forms
from django.db import transaction
from django.forms import formset_factory
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from core.concurrency import posted_token_matches, snapshot_token
from core.ids import parse_pk
from core.web.widgets import PickList
from inspection import photo_slots as slots_lib
from inspection.checklists import ADDABLE_KINDS, _free_name, add_item, parse_limit, update_item
from inspection.models import ChecklistItem

CONTROL = {"class": "form-control form-control-sm"}


class ItemForm(forms.Form):
    """One row. An existing row (``pk`` set) keeps its kind; a new one picks it."""

    pk = forms.IntegerField(required=False, widget=forms.HiddenInput)
    position = forms.IntegerField(required=False, widget=forms.HiddenInput)
    label = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": gettext_lazy("Item text")}),
    )
    kind = forms.ChoiceField(
        choices=ADDABLE_KINDS,
        initial=ChecklistItem.Kind.BOOL,
        required=False,
        widget=PickList(single=True, label=gettext_lazy("Kind"), submit=False),
    )
    rule = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": gettext_lazy("Rule")}),
    )
    limit = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={**CONTROL, "style": "width:5rem", "aria-label": gettext_lazy("Limit")}
        ),
    )
    unit = forms.CharField(
        max_length=16,
        required=False,
        widget=forms.TextInput(
            attrs={**CONTROL, "style": "width:3.5rem", "aria-label": gettext_lazy("Unit")}
        ),
    )
    active = forms.BooleanField(
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"aria-label": pgettext_lazy("checklist", "On")}),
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
            raise forms.ValidationError(_("Enter the text of the item."))
        return label

    def clean_limit(self):
        try:
            return parse_limit(self.cleaned_data.get("limit"))
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None


ItemFormSet = formset_factory(ItemForm, extra=0, can_delete=True, can_delete_extra=True)


class SlotForm(forms.Form):
    """One robot photo slot. A saved row (``key`` set) keeps its key when it is renamed, so the
    photos taken for it stay; a new row gets its key from the name on Save."""

    key = forms.CharField(required=False, widget=forms.HiddenInput)
    position = forms.IntegerField(required=False, widget=forms.HiddenInput)
    label = forms.CharField(
        max_length=slots_lib.LABEL_MAX,
        required=False,
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": gettext_lazy("Photo name")}),
    )
    required = forms.BooleanField(
        required=False, widget=forms.CheckboxInput(attrs={"aria-label": gettext_lazy("Required")})
    )

    def has_changed(self):
        # Moving a row changes its position only; a new row nobody typed in is no row.
        if not self["key"].value():
            return bool((self["label"].value() or "").strip())
        return bool(set(self.changed_data) - {"position"})

    def clean_label(self):
        label = slots_lib.clean_label(self.cleaned_data.get("label"))
        if not label:
            raise forms.ValidationError(_("Enter the name of the photo."))
        if slots_lib.label_key(label) == slots_lib.OTHER:
            raise forms.ValidationError(_("Other photos is always there; choose another name."))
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
            self.name_error = _("Give the checklist a name.")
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
        forms = sorted(
            enumerate(self.formset.forms),
            key=lambda pair: (self._position(pair[1]), pair[0]),
        )
        for _index, form in forms:
            pk = self._pk(form)
            deleted = self.formset.can_delete and self.formset._should_delete_form(form)
            if deleted:
                if pk in self.by_pk:
                    self.by_pk[pk].delete()
                continue
            if not form.has_changed() and pk is None:
                continue
            data = form.cleaned_data
            if pk is not None:
                item = self.by_pk[pk]
                if form.has_changed():
                    update_item(
                        item,
                        label=data["label"],
                        rule=data["rule"],
                        unit=data["unit"],
                        limit=data["limit"],
                        active=data["active"],
                    )
            else:
                item = add_item(
                    checklist,
                    label=data["label"],
                    kind=data["kind"] or ChecklistItem.Kind.BOOL,
                    unit=data["unit"],
                    limit=data["limit"],
                    rule=data["rule"],
                )
                if not data["active"]:
                    item.active = False
                    item.save(update_fields=["active"])
            order.append(item)
        for position, item in enumerate(order):
            if item.position != position:
                item.position = position
                item.save(update_fields=["position"])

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
        forms = sorted(
            enumerate(self.slot_formset.forms),
            key=lambda pair: (self._position(pair[1]), pair[0]),
        )
        rows, used = [], set()
        for _index, form in forms:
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
                form.add_error("label", _("Another photo has this name."))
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
