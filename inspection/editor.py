"""The checklist editor: one form (name and every item row) saved at once.

The page is a formset of item rows. Adding, reordering and removing rows happen in the browser
(``static/js/checklist_editor.js``); nothing reaches the server until Save. A save changes only
what changed, so the checklist's version (``ChecklistTemplate.current_version``) moves on only
when the content did, and inspections already recorded keep the version they were made against.
"""

from django import forms
from django.db import transaction
from django.forms import formset_factory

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
        widget=forms.TextInput(attrs={**CONTROL, "aria-label": "Item text"}),
    )
    kind = forms.ChoiceField(
        choices=ADDABLE_KINDS,
        initial=ChecklistItem.Kind.BOOL,
        required=False,
        widget=forms.Select(attrs={"class": "form-select form-select-sm", "aria-label": "Kind"}),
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
        try:
            return parse_limit(self.cleaned_data.get("limit"))
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None


ItemFormSet = formset_factory(ItemForm, extra=0, can_delete=True, can_delete_extra=True)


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
        self.formset = ItemFormSet(data, initial=initial, prefix="items")
        self.name = (data.get("name", "") if data is not None else checklist.name).strip()
        # An unticked box posts nothing, so a POST without it means off.
        self.requires_photo = (
            data.get("requires_robot_photo") == "on"
            if data is not None
            else checklist.requires_robot_photo
        )
        self.name_error = ""
        for form in self.formset.forms:
            form.item = self.by_pk.get(self._pk(form))

    @staticmethod
    def _pk(form):
        raw = form["pk"].value()
        return int(raw) if str(raw or "").isdigit() else None

    @staticmethod
    def _removed(form) -> bool:
        return bool(getattr(form, "cleaned_data", {}).get("DELETE"))

    def is_valid(self) -> bool:
        valid = self.formset.is_valid()
        if not self.name:
            self.name_error = "Give the checklist a name."
        elif self.name.lower() != self.checklist.name.lower():
            try:
                self.name = _free_name(self.checklist.tournament, self.name)
            except ValueError as exc:
                self.name_error = str(exc)
        self.stale = False
        for form in self.formset.forms:
            pk = self._pk(form)
            if pk is not None and pk not in self.by_pk and not self._removed(form):
                self.stale = True
                valid = False
        return valid and not self.name_error and not self.stale

    @transaction.atomic
    def save(self) -> None:
        checklist = self.checklist
        changed = []
        if self.name != checklist.name:
            checklist.name = self.name
            changed.append("name")
        if self.requires_photo != checklist.requires_robot_photo:
            checklist.requires_robot_photo = self.requires_photo
            changed.append("requires_robot_photo")
        if changed:
            checklist.save(update_fields=changed)
        order = []
        forms = sorted(
            enumerate(self.formset.forms),
            key=lambda pair: (self._position(pair[1]), pair[0]),
        )
        for _, form in forms:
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
        return int(raw) if str(raw or "").lstrip("-").isdigit() else 10**6
