from django import forms

from core.concurrency import ModelForm
from core.models import NotificationSettings


class NotificationSettingsForm(ModelForm):
    class Meta:
        model = NotificationSettings
        fields = [
            "enabled",
            "reminders_enabled",
            "changes_enabled",
            "batch_minutes",
            "email_unactivated_referees",
            "public_follow_enabled",
            "reply_to",
        ]
        labels = {
            "reminders_enabled": "Reminders",
            "changes_enabled": "Schedule change e-mails",
        }

    def clean_batch_minutes(self):
        value = self.cleaned_data["batch_minutes"]
        if not 0 <= value <= 60:
            raise forms.ValidationError("Choose between 0 and 60 minutes.")
        return value
