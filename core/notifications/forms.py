from django import forms
from django.conf import settings

from core.models import NotificationSettings


class NotificationSettingsForm(forms.ModelForm):
    class Meta:
        model = NotificationSettings
        fields = [
            "enabled",
            "reminders_enabled",
            "reminder_lead_minutes",
            "changes_enabled",
            "batch_minutes",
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
        if data.get("enabled") and not settings.PUBLIC_BASE_URL:
            self.add_error(
                "enabled",
                "Notifications cannot be switched on yet: the server has no PUBLIC_BASE_URL, "
                "so links in the emails cannot be built. Ask whoever runs the server.",
            )
        return data
