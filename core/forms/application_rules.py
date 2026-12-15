"""The Settings tab's volunteer application rules: the approval mode and its hold, the dates the
volunteers may approve and close on, the draft reminder and whether volunteers get a T-shirt.
Choosing the international mode turns peer approval (``volunteers_may_decide_requests``) off:
there the two sides decide. An organizer may turn it on again afterwards."""

from django import forms

from core.models import Tournament
from core.people.approval_models import ApprovalMode
from core.web.widgets import PickList


class ApplicationRulesForm(forms.ModelForm):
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
