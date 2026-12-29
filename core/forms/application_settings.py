"""Volunteer application settings forms: approval rules/on-site switches and response times."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.models import Tournament
from core.people.approval_models import ApprovalMode
from core.people.onsite import copy_site_points
from core.people.response_times import KINDS
from core.web.widgets import PickList


class ApplicationRulesForm(ModelForm):
    approval_hold_hours = Tournament._meta.get_field("approval_hold_hours").formfield(min_value=1)
    draft_reminder_days = Tournament._meta.get_field("draft_reminder_days").formfield(min_value=1)

    class Meta:
        model = Tournament
        fields = (
            "approval_mode",
            "approval_hold_hours",
            "peer_approval_from",
            "draft_reminder_days",
            "visa_letters_by",
            "checkin_enabled",
            "vouchers_enabled",
        )
        widgets = {
            "approval_mode": PickList(single=True, label=_("Approval mode")),
            "visa_letters_by": PickList(single=True, label=_("Who sends visa letters?")),
            "peer_approval_from": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.approval_mode != ApprovalMode.INTERNATIONAL:
            del self.fields["visa_letters_by"]  # only international tournaments ask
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
        tournament = super().save(commit=commit)
        if commit and "checkin_enabled" in self.changed_data and tournament.checkin_enabled:
            copy_site_points(tournament)
        return tournament


class ResponseTimesForm(ModelForm):
    class Meta:
        model = Tournament
        fields = tuple(name for kind in KINDS for name in (kind.days_field, kind.by_field))
        widgets = {kind.by_field: forms.DateInput(attrs={"type": "date"}) for kind in KINDS}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for kind in KINDS:
            days, by = self.fields[kind.days_field], self.fields[kind.by_field]
            days.label = f"{kind.label}: {kind.days_after}"
            by.label = _("%(todo)s: due by") % {"todo": kind.label}
            days.widget.attrs.update({"class": "form-control", "min": 0})
            by.widget.attrs["class"] = "form-control"

    def rows(self):
        """(kind, days field, date field) per kind, in the order of ``KINDS``: the card's table."""
        return [(kind, self[kind.days_field], self[kind.by_field]) for kind in KINDS]
