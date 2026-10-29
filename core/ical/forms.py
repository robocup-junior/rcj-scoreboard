"""The feed settings form and its kind rules (#411).

The URL is a secret: the create form takes it, the edit form never shows it (a "Replace URL"
field instead, and the masked address as text)."""

from __future__ import annotations

from django import forms
from django.conf import settings

from core.ical.fetch import FeedFetchError, normalise_url, validate_url
from core.ical_models import CalendarFeed, CalendarFeedRule


def _clean_url(raw: str) -> str:
    url = normalise_url(raw)
    try:
        validate_url(url)
    except FeedFetchError as exc:
        raise forms.ValidationError(str(exc)) from None
    return url


class FeedForm(forms.ModelForm):
    url = forms.CharField(
        label="Calendar address",
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "spellcheck": "false", "placeholder": "https://…"}
        ),
        help_text=(
            "The https address of an iCal feed (Google Calendar's \"secret address in iCal "
            'format", Nextcloud, Outlook). Calendars that need a sign-in do not work. '
            "Treat this address like a password."
        ),
    )

    class Meta:
        model = CalendarFeed
        fields = ["name", "default_kind", "leagues", "show_public", "enabled", "interval_minutes"]
        labels = {
            "default_kind": "What entries mean",
            "leagues": "Applies to",
            "show_public": "Public by default",
            "enabled": "Sync this calendar",
            "interval_minutes": "Check every (minutes)",
        }
        help_texts = {
            "default_kind": "Used unless one of the rules below, or a choice on a single entry, decides.",
            "leagues": "Leave empty for every league.",
            "show_public": (
                "Off (default): imported entries are staff-only. On: they may show on team "
                "calendars and public pages. You can still choose per entry on the calendar's "
                "page. Shared calendars often hold private entries, so check first."
            ),
            "interval_minutes": "At least 15.",
        }
        widgets = {"leagues": forms.CheckboxSelectMultiple}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.instance.tournament = tournament
        self.fields["leagues"].queryset = tournament.leagues.all()
        self.fields["leagues"].required = False
        self.editing = bool(self.instance.pk)
        if self.editing:
            # Never put the stored address in the page.
            self.fields["url"].label = "Replace the address"
            self.fields["url"].required = False
            self.fields[
                "url"
            ].help_text = "Leave empty to keep the current address. Paste a new one to replace it."
            self.initial.pop("url", None)

    def clean_url(self):
        raw = (self.cleaned_data.get("url") or "").strip()
        if not raw:
            if self.editing:
                return ""
            raise forms.ValidationError("Enter the calendar address.")
        return _clean_url(raw)

    def clean_interval_minutes(self):
        value = self.cleaned_data["interval_minutes"]
        if value < 15:
            raise forms.ValidationError("At least 15 minutes.")
        return value

    def clean(self):
        cleaned = super().clean()
        if not self.editing:
            existing = self.tournament.calendar_feeds.count()
            if existing >= settings.ICAL_FEEDS_PER_TOURNAMENT:
                raise forms.ValidationError(
                    f"A tournament can have at most {settings.ICAL_FEEDS_PER_TOURNAMENT} calendar feeds."
                )
        return cleaned

    @property
    def new_url(self) -> str:
        return self.cleaned_data.get("url", "")

    def save(self, commit=True):
        feed = super().save(commit=False)
        url_changed = bool(self.new_url) and self.new_url != feed.url
        if self.new_url:
            feed.url = self.new_url
            if url_changed:  # a different calendar: forget what we knew about the old one
                feed.etag = feed.last_modified = feed.content_hash = ""
        self.url_changed = url_changed and self.editing
        if commit:
            feed.save()
            self.save_m2m()
        return feed


class RuleForm(forms.ModelForm):
    class Meta:
        model = CalendarFeedRule
        fields = ["field", "contains", "kind"]
        labels = {"field": "If the", "contains": "contains", "kind": "it is"}

    def clean_contains(self):
        value = self.cleaned_data["contains"].strip()
        if not value:
            raise forms.ValidationError("Enter the text to look for.")
        return value


RuleFormSet = forms.inlineformset_factory(
    CalendarFeed, CalendarFeedRule, form=RuleForm, extra=2, can_delete=True, max_num=20
)
