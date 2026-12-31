"""Mark as no-show (``core.people.no_show``): the reason and whether they told us."""

from django import forms

from core.people.onsite_models import NO_SHOW_REASON_MAX


class NoShowForm(forms.Form):
    told_us = forms.TypedChoiceField(
        label="Did they tell you in advance?",
        choices=[("yes", "Yes"), ("no", "No")],
        coerce=lambda value: value == "yes",
        widget=forms.RadioSelect,
    )
    reason = forms.CharField(
        label="Reason",
        max_length=NO_SHOW_REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="The organizers and the LOC see it, here and at later tournaments the volunteer applies to.",
    )
