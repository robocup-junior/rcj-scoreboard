"""Volunteer application settings: the kind of event, draft reminders, registration and
accommodation reminders, visa letters, the Symposium, the chat link and the On site switches
(check-in and its reminders, food vouchers). What the form asks and offers: ``core.forms.volunteer_form_settings``.

Whether visa letters are offered at all is the admins' to say; who sends them is the organizers'.
A draft reminder waits at least a day. Turning check-in on gives a tournament without check-in
points a copy of the site's default points. The form's token (``core.concurrency.ModelForm``)
keeps an older settings page from overwriting another organizer's change to these fields.
"""

from django import forms
from django.urls import reverse
from django.utils.html import format_html

from core.concurrency import ModelForm
from core.models import Tournament
from core.people.approval_models import ApprovalMode
from core.people.models import Person
from core.people.onsite import copy_site_points
from core.people.response_times import KINDS
from core.web.widgets import PickList

#: Settings only an international event has.
INTERNATIONAL_ONLY = ("cvent_due_on", "registration_reminder_days", "visa_letters_by")


class ApplicationRulesForm(ModelForm):
    # Empty still turns the reminder off.
    draft_reminder_days = Tournament._meta.get_field("draft_reminder_days").formfield(min_value=1)

    class Meta:
        model = Tournament
        fields = (
            "approval_mode",
            "committees_accept",
            "draft_reminder_days",
            "cvent_due_on",
            "registration_reminder_days",
            "accommodation_reminder_days",
            "visa_letters_offered",
            "visa_letters_by",
            "symposium_enabled",
            "volunteer_chat_url",
            "checkin_enabled",
            "checkin_reminder_before",
            "checkin_reminder_at",
            "vouchers_enabled",
        )
        widgets = {
            "approval_mode": PickList(single=True, label="Kind of tournament"),
            "visa_letters_by": PickList(single=True, label="Who sends visa letters?"),
            "cvent_due_on": forms.DateInput(attrs={"type": "date"}),
            "checkin_reminder_at": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }

    def __init__(self, *args, admin: bool, **kwargs):
        super().__init__(*args, **kwargs)
        if not admin:
            del self.fields["visa_letters_offered"]
        if self.instance.approval_mode != ApprovalMode.INTERNATIONAL:
            for name in INTERNATIONAL_ONLY:
                del self.fields[name]
        else:
            del self.fields["committees_accept"]  # their committees always choose
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input d-block"
                continue
            if not isinstance(field.widget, PickList):
                field.widget.attrs["class"] = "form-control"

    def clean_approval_mode(self):
        """Only an international tournament sends the acceptance emails as a step of their own, so
        whoever waits for theirs would be on no list after the switch."""
        mode = self.cleaned_data["approval_mode"]
        waiting = self.instance.people.filter(status=Person.Status.APPLIED, chosen_at__isnull=False)
        if mode != ApprovalMode.INTERNATIONAL and waiting.exists():
            page = reverse("tournament:applications_emails", kwargs={"slug": self.instance.slug})
            raise forms.ValidationError(
                format_html(
                    'Accepted volunteers still wait for their email. Send it on the tab <a href="{}">'
                    "Acceptance emails</a> first.",
                    page,
                )
            )
        return mode

    def clean(self):
        """An application that is with a league committee would be on no list without that step."""
        cleaned = super().clean()
        if not cleaned.get("approval_mode"):
            return cleaned  # it has its own error
        stays = cleaned["approval_mode"] == ApprovalMode.INTERNATIONAL or cleaned.get(
            "committees_accept", self.instance.committees_accept
        )
        sent = self.instance.people.filter(
            status=Person.Status.APPLIED, group_league__isnull=False, chosen_at__isnull=True
        )
        if not stays and sent.exists():
            page = reverse("tournament:applications_committee", kwargs={"slug": self.instance.slug})
            raise forms.ValidationError(
                format_html(
                    'Some applications are <a href="{}">with a league committee</a>. Wait until '
                    "it has decided them, or decide them yourself first.",
                    page,
                )
            )
        return cleaned

    def save(self, commit=True):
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
            days.label = f"{kind.label}: days after {kind.after}"
            by.label = f"{kind.label}: due by"
            days.widget.attrs.update({"class": "form-control", "min": 0})
            by.widget.attrs["class"] = "form-control"

    def rows(self):
        """(kind, days field, date field) per kind, in the order of ``KINDS``: the card's table."""
        return [(kind, self[kind.days_field], self[kind.by_field]) for kind in KINDS]
