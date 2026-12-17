"""Accommodation (Shape 4) forms: the tournament's beds and blocks, a volunteer's request with
the proof of travel, and a confirmer's decision. The rules are in ``core.people.accommodation``."""

from django import forms
from django.forms import BaseModelFormSet, modelformset_factory

from core.forms.datetime import localize_datetime_fields
from core.models import AccommodationBlock, Role, Tournament
from core.people.accommodation import (
    GENERAL,
    MAX_FILE_BYTES,
    MAX_FILE_MB,
    MAX_FILES,
    offered_nights,
)
from core.web.widgets import PickList


def _style(form):
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs["class"] = "form-check-input"
        elif isinstance(widget, (forms.CheckboxSelectMultiple, forms.RadioSelect, forms.FileInput)):
            continue
        else:
            widget.attrs.setdefault("class", "form-control")


# --- the Blocks tab ---------------------------------------------------------------------------


class AccommodationSettingsForm(forms.ModelForm):
    """The switch, the total beds per night and the beds of General."""

    class Meta:
        model = Tournament
        fields = ("accommodation_enabled", "accommodation_total_beds", "accommodation_general_beds")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        for name in ("accommodation_total_beds", "accommodation_general_beds"):
            self.fields[name].widget.attrs["class"] = "form-control form-control-sm"


class BlockForm(forms.ModelForm):
    """One block: its name, its beds per night and the roles whose volunteers sleep in it."""

    roles = forms.ModelMultipleChoiceField(
        queryset=Role.objects.none(),
        required=False,
        label="Roles that use it",
        widget=PickList(popover="Roles", empty="none", noun="roles selected", submit=False),
    )

    class Meta:
        model = AccommodationBlock
        fields = ("name", "beds")

    def __init__(self, *args, roles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["roles"].queryset = roles
        if self.instance.pk:
            self.initial["roles"] = [
                pk
                for pk, block_id in roles.values_list("pk", "accommodation_block")
                if block_id == self.instance.pk
            ]
        self.fields["name"].widget.attrs.update(
            {"class": "form-control form-control-sm", "placeholder": "New block"}
        )
        self.fields["beds"].widget.attrs.update(
            {"class": "form-control form-control-sm", "style": "max-width: 6rem"}
        )


class BaseBlockFormSet(BaseModelFormSet):
    """The blocks of a tournament, with an empty row to add one. A role sleeps in one block, and
    no two blocks (nor a block and General) share a name."""

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        names: set[str] = {GENERAL.casefold()}
        picked: dict[int, str] = {}
        for form in self.forms:
            if not form.has_changed() and not form.instance.pk:
                continue
            if self.can_delete and self._should_delete_form(form):
                continue
            name = form.cleaned_data.get("name", "")
            if name.casefold() in names:
                form.add_error("name", f"There is already a block named {name}.")
            names.add(name.casefold())
            for role in form.cleaned_data.get("roles", ()):
                if role.pk in picked:
                    form.add_error(
                        "roles", f"{role.label} is in the block {picked[role.pk]} already."
                    )
                picked[role.pk] = name

    def save_blocks(self, tournament) -> None:
        """Save the blocks of ``tournament`` and point each role at the block that picked it
        (General when none did). A deleted block's roles and requests move to General."""
        for block in self.save(commit=False):
            block.tournament = tournament
            block.save()
        for block in self.deleted_objects:
            block.delete()
        wanted: dict[int, int] = {}
        for form in self.forms:
            block = form.instance
            if block.pk is None or block in self.deleted_objects:
                continue
            for role in form.cleaned_data.get("roles", ()):
                wanted[role.pk] = block.pk
        for role in Role.objects.filter(tournament=tournament):
            block_id = wanted.get(role.pk)
            if role.accommodation_block_id != block_id:
                role.accommodation_block_id = block_id
                role.save(update_fields=["accommodation_block"])


BlockFormSet = modelformset_factory(
    AccommodationBlock,
    form=BlockForm,
    formset=BaseBlockFormSet,
    extra=1,
    can_delete=True,
)


def block_formset(tournament, data=None):
    """The Blocks tab's formset for ``tournament``."""
    return BlockFormSet(
        data,
        queryset=AccommodationBlock.objects.filter(tournament=tournament),
        prefix="blocks",
        form_kwargs={"roles": Role.objects.filter(tournament=tournament).select_related("league")},
    )


# --- the volunteer's request ------------------------------------------------------------------


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Several files in one input; cleans to a list."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(item, initial) for item in data if item]
        return [single(data, initial)] if data else []


class VolunteerAccommodationForm(forms.Form):
    """A volunteer's request for a bed: the nights, a note and times, and the proof of travel
    (files, a link or both, with a note). A missing proof only warns (the view says so)."""

    need_bed = forms.BooleanField(required=False, label="I need a bed")
    nights = forms.MultipleChoiceField(
        required=False,
        label="Nights",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    arrival_at = forms.DateTimeField(required=False, label="Arrival (optional)")
    departure_at = forms.DateTimeField(required=False, label="Departure (optional)")
    note = forms.CharField(
        required=False,
        max_length=1000,
        label="Note (optional)",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    files = MultipleFileField(
        required=False,
        label="Upload a file",
        help_text=f"A PDF or a photo of your ticket or booking. Up to {MAX_FILES} files, "
        f"{MAX_FILE_MB} MB each.",
    )
    proof_link = forms.URLField(
        required=False, max_length=500, label="Or a link to your ticket or booking"
    )
    proof_note = forms.CharField(
        required=False,
        max_length=200,
        label="Note on the proof (optional)",
        help_text="For example the password of the link.",
    )
    remove = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)

    def __init__(self, *args, tournament, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.stored = list(request.files.all()) if request else []
        self.fields["nights"].choices = [(n.key, n.label) for n in offered_nights(tournament)]
        self.fields["remove"].choices = [(str(f.pk), f.original_name) for f in self.stored]
        self.fields["files"].widget.attrs["accept"] = "application/pdf,image/*"
        localize_datetime_fields(self, tournament, "arrival_at", "departure_at")
        _style(self)

    def clean_files(self):
        uploads = self.cleaned_data["files"]
        for upload in uploads:
            if upload.size > MAX_FILE_BYTES:
                raise forms.ValidationError(
                    f"{upload.name}: File is too large (max {MAX_FILE_MB} MB)."
                )
        return uploads

    def clean(self):
        data = super().clean()
        if not data.get("need_bed"):
            return data
        if not data.get("nights"):
            self.add_error("nights", "Tick the nights you need a bed.")
        arrival, departure = data.get("arrival_at"), data.get("departure_at")
        if arrival and departure and departure <= arrival:
            self.add_error("departure_at", "The departure is after the arrival.")
        kept = len(self.stored) - len(data.get("remove", ()))
        if kept + len(data.get("files", ())) > MAX_FILES:
            self.add_error("files", f"At most {MAX_FILES} files. Delete one first.")
        return data


# --- the confirmer's decision -----------------------------------------------------------------


class ConfirmForm(forms.Form):
    """A confirmer's decision on one request: as asked, with other nights or another block, or
    sent back to the volunteer with a note."""

    APPROVE, CHANGE, REWORK = "approve", "change", "rework"

    decision = forms.ChoiceField(
        label="Decision",
        choices=[
            (APPROVE, "Approve: confirm the request as asked"),
            (CHANGE, "Approve with changes: edit the nights or the block, then confirm"),
            (REWORK, "Rework: send the request back to the volunteer with a note"),
        ],
        initial=APPROVE,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    nights = forms.MultipleChoiceField(
        required=False,
        label="Nights",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    block = forms.ChoiceField(
        required=False,
        label="Block",
        widget=PickList(single=True, label="Block", empty=GENERAL),
    )
    note = forms.CharField(
        required=False,
        max_length=1000,
        label="Note to the volunteer (optional)",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )

    def __init__(self, *args, tournament, blocks, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["nights"].choices = [(n.key, n.label) for n in offered_nights(tournament)]
        self.fields["block"].choices = [(str(b.pk), b.name) for b in blocks] + [("", GENERAL)]

    def clean(self):
        data = super().clean()
        decision = data.get("decision")
        if decision == self.CHANGE and not data.get("nights"):
            self.add_error("nights", "Tick at least one night.")
        if decision == self.REWORK and not data.get("note"):
            self.add_error("note", "Tell the volunteer what to change.")
        return data

    @property
    def block_id(self) -> int | None:
        value = self.cleaned_data.get("block")
        return int(value) if value else None
