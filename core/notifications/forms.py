from django import forms
from django.conf import settings

from core.models import NotificationSettings


class NotificationSettingsForm(forms.ModelForm):
    class Meta:
        model = NotificationSettings
        fields = [
            "enabled",
            "reminders_enabled",
            "changes_enabled",
            "batch_minutes",
            "urgent_minutes",
            "public_follow_enabled",
            "reply_to",
        ]

    def clean_batch_minutes(self):
        value = self.cleaned_data["batch_minutes"]
        if not 0 <= value <= 60:
            raise forms.ValidationError("Choose between 0 and 60 minutes.")
        return value

    def clean_urgent_minutes(self):
        value = self.cleaned_data["urgent_minutes"]
        if not 0 <= value <= 1440:
            raise forms.ValidationError("Choose between 0 and 1440 minutes.")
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
