"""The batch shift form: move the selected matches by a number of minutes."""

from django import forms


class ShiftMinutesForm(forms.Form):
    minutes = forms.IntegerField(
        min_value=-1440,
        max_value=1440,
        label="Shift selected matches by (minutes)",
        help_text=(
            "Use a negative number to start earlier. A result that is not on the 5-minute "
            "grid asks you to confirm. All selected matches move together or none do."
        ),
    )

    def clean_minutes(self):
        value = self.cleaned_data["minutes"]
        if not value:
            raise forms.ValidationError("Enter a nonzero number of minutes.")
        return value
