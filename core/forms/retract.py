"""The forms of retracting and deleting an application (``core.people.retract``)."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.people.models import ApplicationMarker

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

    reason = _reason_field(_("Reason (optional)"), _("The organizers see it with your request."))


class ApplicationDeleteForm(forms.Form):
    """The organizer's confirm: why the application goes, and the reason kept with it."""

    kind = forms.ChoiceField(
        label=_("Why it is deleted"),
        choices=ApplicationMarker.Kind.choices,
        initial=ApplicationMarker.Kind.RETRACTED,
        widget=forms.RadioSelect,
    )
    reason = _reason_field(
        _("Reason"),
        _("Kept with their name, e-mail and the date; only this tournament's organizers see it."),
    )
