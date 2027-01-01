"""Volunteer application settings: the kind of event, the approval steps, draft reminders, visa letters, the chat link
and the On site switches (check-in, food vouchers).

A draft reminder waits at least a day. Turning check-in on gives a tournament without check-in
points a copy of the site's default points. The form's token (``core.concurrency.ModelForm``)
keeps an older settings page from overwriting another organizer's change to these fields.
"""

from django import forms
from django.db.models import Q
from django.urls import reverse
from django.utils.html import format_html

from core.concurrency import ModelForm
from core.models import Tournament
from core.people.approval_models import APPROVAL_STEPS, STEP_PRESETS, ApprovalMode
from core.people.models import Person
from core.people.onsite import copy_site_points
from core.people.response_times import KINDS
from core.web.widgets import PickList


class ApplicationRulesForm(ModelForm):
    # Empty still turns the reminder off.
    draft_reminder_days = Tournament._meta.get_field("draft_reminder_days").formfield(min_value=1)

    class Meta:
        model = Tournament
        fields = (
            "approval_mode",
            *APPROVAL_STEPS,
            "draft_reminder_days",
            "visa_letters_by",
            "volunteer_chat_url",
            "checkin_enabled",
            "vouchers_enabled",
        )
        widgets = {
            "approval_mode": PickList(single=True, label="Kind of tournament"),
            "visa_letters_by": PickList(single=True, label="Who sends visa letters?"),
        }

    def __init__(self, data=None, *args, **kwargs):
        if data is not None and (preset := STEP_PRESETS.get(data.get("preset"))):
            data = {**data.dict(), **{step: "on" if on else "" for step, on in preset.items()}}
        super().__init__(data, *args, **kwargs)
        if self.instance.approval_mode != ApprovalMode.INTERNATIONAL:
            del self.fields["visa_letters_by"]  # only international tournaments ask
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input d-block"
                continue
            if not isinstance(field.widget, PickList):
                field.widget.attrs["class"] = "form-control"

    def clean_acceptance_email_step(self):
        """Without this step, whoever still waits for their acceptance email would be on no list."""
        on = self.cleaned_data["acceptance_email_step"]
        waiting = self.instance.people.filter(status=Person.Status.APPLIED, chosen_at__isnull=False)
        if not on and waiting.exists():
            page = reverse("tournament:applications_emails", kwargs={"slug": self.instance.slug})
            raise forms.ValidationError(
                format_html(
                    'Accepted volunteers still wait for their email. Send it on the tab <a href="{}">'
                    "Acceptance emails</a> first.",
                    page,
                )
            )
        return on

    def clean_committees_accept(self):
        """An application that is with a league committee would be on no list without that step."""
        on = self.cleaned_data["committees_accept"]
        sent = self.instance.people.filter(
            Q(group_league__isnull=False) | ~Q(group_sport=""),
            status=Person.Status.APPLIED,
            chosen_at__isnull=True,
        )
        if not on and sent.exists():
            page = reverse("tournament:applications_committee", kwargs={"slug": self.instance.slug})
            raise forms.ValidationError(
                format_html(
                    'Some applications are <a href="{}">with a league committee</a>. Wait until '
                    "it has decided them, or decide them yourself first.",
                    page,
                )
            )
        return on

    def clean(self):
        """A tournament that becomes international gets the three approval steps, unless the same
        save also changes one of them."""
        cleaned = super().clean()
        changed = set(self.changed_data)
        becomes_international = (
            "approval_mode" in changed
            and cleaned.get("approval_mode") == ApprovalMode.INTERNATIONAL
        )
        if (
            becomes_international
            and not changed & set(APPROVAL_STEPS)
            and "preset" not in self.data
        ):
            cleaned.update(STEP_PRESETS["international"])
        return cleaned

    def step_fields(self):
        """The approval steps: a part of the page of their own."""
        return [self[name] for name in APPROVAL_STEPS]

    def other_fields(self):
        return [field for field in self.visible_fields() if field.name not in APPROVAL_STEPS]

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
