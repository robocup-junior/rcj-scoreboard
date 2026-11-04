from django import forms
from django.conf import settings

from core.models import NotificationSettings


class NotificationSettingsForm(forms.ModelForm):
    quiet_start = forms.TimeField(
        required=False,
        label="Quiet hours start",
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        help_text="Tournament time. Leave both quiet-hours fields empty for no quiet hours.",
    )
    quiet_end = forms.TimeField(
        required=False,
        label="Quiet hours end",
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    )

    class Meta:
        model = NotificationSettings
        fields = [
            "enabled",
            "reminders_enabled",
            "reminder_lead_minutes",
            "changes_enabled",
            "batch_minutes",
            "quiet_start",
            "quiet_end",
            "email_unactivated_referees",
            "public_follow_enabled",
            "reply_to",
        ]

    def clean_reminder_lead_minutes(self):
        value = self.cleaned_data["reminder_lead_minutes"]
        if not 5 <= value <= 240:
            raise forms.ValidationError("Choose between 5 and 240 minutes.")
        return value

    def clean_batch_minutes(self):
        value = self.cleaned_data["batch_minutes"]
        if not 0 <= value <= 60:
            raise forms.ValidationError("Choose between 0 and 60 minutes.")
        return value

    def clean(self):
        data = super().clean()
        if bool(data.get("quiet_start")) != bool(data.get("quiet_end")):
            self.add_error("quiet_end", "Set both quiet-hours times, or neither.")
        if data.get("enabled") and not settings.PUBLIC_BASE_URL:
            self.add_error(
                "enabled",
                "Notifications cannot be switched on yet: the server has no PUBLIC_BASE_URL, "
                "so links in the emails cannot be built. Ask whoever runs the server.",
            )
        return data
