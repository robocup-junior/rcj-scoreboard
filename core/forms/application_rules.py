"""The Settings tab's volunteer application rules: the approval mode and its hold, the dates the
volunteers may approve and close on, and the draft reminder."""

from django import forms

from core.models import Tournament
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
        )
        widgets = {
            "approval_mode": PickList(single=True, label="Approval mode"),
            "peer_approval_from": forms.DateInput(attrs={"type": "date"}),
            "volunteer_applications_close_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, PickList):
                field.widget.attrs["class"] = "form-control"
