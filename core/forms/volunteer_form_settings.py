"""The settings of the volunteer form, on the tab Form of Volunteer applications: until when it is
open, which days and roles it offers, and what it asks."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.forms.join import wish_choices
from core.models import Tournament
from core.people.names import shown_role_label


class _RoleTicks(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, role):
        return shown_role_label(role)


class VolunteerFormSettingsForm(ModelForm):
    # Empty means none: volunteers help on the tournament's days only.
    availability_days_before = Tournament._meta.get_field("availability_days_before").formfield(
        required=False
    )
    availability_days_after = Tournament._meta.get_field("availability_days_after").formfield(
        required=False
    )
    offered_roles = _RoleTicks(
        queryset=None,
        label=_("Roles volunteers can pick"),
        error_messages={"required": _("Tick at least one role.")},
        help_text=_(
            "A role without a tick stays in the tournament: you can still give it to "
            "people, and someone who already wished for it keeps the wish."
        ),
    )

    class Meta:
        model = Tournament
        fields = (
            "volunteer_applications_close_on",
            "availability_days_before",
            "availability_days_after",
            "tshirts_enabled",
            "asks_dietary",
        )
        widgets = {
            "volunteer_applications_close_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.roles = wish_choices(self.instance, every=True)
        self.fields["offered_roles"].queryset = self.roles
        self.initial["offered_roles"] = self._offered()
        for name, field in self.fields.items():
            is_tick = isinstance(field.widget, forms.CheckboxInput) or name == "offered_roles"
            field.widget.attrs["class"] = "form-check-input" if is_tick else "form-control"

    def _offered(self) -> list[int]:
        return sorted(role.pk for role in wish_choices(self.instance))

    def token_values(self, obj):
        # The page's token states the ticks it shows; a save compares it with the roles as they
        # are now (``obj`` is then the row read again).
        offered = self.initial["offered_roles"] if obj is self.instance else self._offered()
        return {**super().token_values(obj), "offered_roles": offered}

    def clean_availability_days_before(self):
        return self.cleaned_data["availability_days_before"] or 0

    def clean_availability_days_after(self):
        return self.cleaned_data["availability_days_after"] or 0

    def save(self, commit=True):
        tournament = super().save(commit=commit)
        ticked = {role.pk for role in self.cleaned_data["offered_roles"]}
        for role in self.roles:
            if role.on_volunteer_form != (role.pk in ticked):
                role.on_volunteer_form = role.pk in ticked
                role.save(update_fields=["on_volunteer_form"])
        return tournament
