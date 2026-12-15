"""The Settings tab's volunteer application rules: the approval mode and its hold, the dates the
volunteers may approve and close on, the draft reminder and whether volunteers get a T-shirt.
Choosing the international mode turns peer approval (``volunteers_may_decide_requests``) off:
there the two sides decide. An organizer may turn it on again afterwards. The hold and the
reminder take at least one hour or day: a zero hold would accept at once, and a zero-day reminder
would go out on every run."""

from django import forms

from core.models import Tournament
from core.people.approval_models import ApprovalMode
from core.web.widgets import PickList


class ApplicationRulesForm(forms.ModelForm):
    approval_hold_hours = Tournament._meta.get_field("approval_hold_hours").formfield(min_value=1)
    # Empty still turns the reminder off.
    draft_reminder_days = Tournament._meta.get_field("draft_reminder_days").formfield(min_value=1)

    class Meta:
        model = Tournament
        fields = (
            "approval_mode",
            "approval_hold_hours",
            "peer_approval_from",
            "volunteer_applications_close_on",
            "draft_reminder_days",
            "tshirts_enabled",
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
        return super().save(commit=commit)
