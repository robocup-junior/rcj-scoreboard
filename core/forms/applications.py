"""The forms of volunteer applications: the two cards of their Settings tab (the rules, and the
response times of the volunteer to-dos), and retracting and deleting one application
(``core.people.retract``). A settings form's token (``core.concurrency.ModelForm``) keeps an older
page from overwriting another organizer's change."""

from django import forms

from core.concurrency import ModelForm
from core.models import Tournament
from core.people.approval_models import ApprovalMode
from core.people.models import ApplicationMarker
from core.people.onsite import copy_site_points
from core.people.response_times import KINDS
from core.web.widgets import PickOne


class ApplicationRulesForm(ModelForm):
    """Choosing international mode turns peer approval off; an organizer may turn it back on
    later. Turning check-in on gives a tournament without check-in points a copy of the site's."""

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
            "approval_mode": PickOne("Approval mode"),
            "peer_approval_from": forms.DateInput(attrs={"type": "date"}),
            "volunteer_applications_close_on": forms.DateInput(attrs={"type": "date"}),
        }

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


class ResponseTimesForm(ModelForm):
    """For each kind of volunteer to-do (``KINDS``), the days after what started the wait and the
    date it is due by. Both empty: no due time. Zero days: due as soon as it starts."""

    class Meta:
        model = Tournament
        fields = tuple(name for kind in KINDS for name in (kind.days_field, kind.by_field))
        widgets = {kind.by_field: forms.DateInput(attrs={"type": "date"}) for kind in KINDS}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for kind in KINDS:
            days, by = self.fields[kind.days_field], self.fields[kind.by_field]
            days.label = f"{kind.label}: days after {kind.after}"
            by.label = f"{kind.label}: due by"
            days.widget.attrs["min"] = 0

    def rows(self):
        """(kind, days field, date field) per kind, in the order of ``KINDS``: the card's table."""
        return [(kind, self[kind.days_field], self[kind.by_field]) for kind in KINDS]


REASON_MAX = 1000


def _reason_field(label: str, help_text: str) -> forms.CharField:
    return forms.CharField(
        label=label,
        required=False,
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=help_text,
    )


class RetractRequestForm(forms.Form):
    """The volunteer's request: an optional reason for the organizers."""

    reason = _reason_field("Reason (optional)", "The organizers see it with your request.")


class ApplicationDeleteForm(forms.Form):
    """The organizer's confirm: why the application goes, and the reason kept with it."""

    kind = forms.ChoiceField(
        label="Why it is deleted",
        choices=ApplicationMarker.Kind.choices,
        initial=ApplicationMarker.Kind.RETRACTED,
        widget=forms.RadioSelect,
    )
    reason = _reason_field(
        "Reason",
        "Kept with their name, e-mail and the date; only this tournament's organizers see it.",
    )
