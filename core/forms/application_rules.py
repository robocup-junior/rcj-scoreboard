"""The Settings tab's volunteer application rules: the approval mode and its hold, the dates the
volunteers may approve and close on, the draft reminder, whether volunteers get a T-shirt, and
the On site switches (check-in, food vouchers, dietary requirements). Turning check-in on gives a
tournament without check-in points a copy of the site's default points.
Choosing the international mode turns peer approval (``volunteers_may_decide_requests``) off:
there the two sides decide. An organizer may turn it on again afterwards. The hold and the
reminder take at least one hour or day: a zero hold would accept at once, and a zero-day reminder
would go out on every run."""

from django import forms

from core.models import Tournament
from core.people.approval_models import ApprovalMode
from core.people.onsite import copy_site_points
from core.web.widgets import PickList


class ApplicationRulesForm(forms.ModelForm):
    approval_hold_hours = Tournament._meta.get_field("approval_hold_hours").formfield(min_value=1)
    # Empty still turns the reminder off.
    draft_reminder_days = Tournament._meta.get_field("draft_reminder_days").formfield(min_value=1)
    # Empty means none: volunteers help on the tournament's days only.
    availability_days_before = Tournament._meta.get_field("availability_days_before").formfield(
        required=False
    )
    availability_days_after = Tournament._meta.get_field("availability_days_after").formfield(
        required=False
    )

    class Meta:
        model = Tournament
        fields = (
            "approval_mode",
            "approval_hold_hours",
            "peer_approval_from",
            "volunteer_applications_close_on",
            "draft_reminder_days",
            "availability_days_before",
            "availability_days_after",
            "tshirts_enabled",
            "checkin_enabled",
            "vouchers_enabled",
            "asks_dietary",
        )
        widgets = {
            "approval_mode": PickList(single=True, label="Approval mode"),
            "peer_approval_from": forms.DateInput(attrs={"type": "date"}),
            "volunteer_applications_close_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input d-block"
                continue
            if not isinstance(field.widget, PickList):
                field.widget.attrs["class"] = "form-control"

    def clean_availability_days_before(self):
        return self.cleaned_data["availability_days_before"] or 0

    def clean_availability_days_after(self):
        return self.cleaned_data["availability_days_after"] or 0

    @property
    def peer_approval_turned_off(self) -> bool:
        """Whether this save switches to the international mode with peer approval on."""
        return (
            "approval_mode" in self.changed_data
            and self.cleaned_data["approval_mode"] == ApprovalMode.INTERNATIONAL
            and self.instance.volunteers_may_decide_requests
        )

    def save(self, commit=True):
        if self.peer_approval_turned_off:
            self.instance.volunteers_may_decide_requests = False  # saved with the rest
        tournament = super().save(commit=commit)
        if commit and "checkin_enabled" in self.changed_data and tournament.checkin_enabled:
            copy_site_points(tournament)
        return tournament
