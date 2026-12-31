"""The form of Email volunteers (core.views.volunteer_message)."""

from __future__ import annotations

from uuid import uuid4

from django import forms
from django.utils.html import strip_tags

from core.mail.compose_views import localhost_links
from core.people.messages import ONE_BY_ONE, VALUES, is_closed, unknown_values
from core.richtext import sanitize_host_html
from core.web.widgets import PickGroup, PickList


class VolunteerMessageForm(forms.Form):
    """An email to some of ``people`` (``core.people.messages.reachable``)."""

    to = forms.TypedMultipleChoiceField(
        label="To",
        coerce=int,
        widget=PickList(
            noun="volunteers selected",
            noun_one="volunteer selected",
            search_label="Search volunteers",
            label="Volunteers",
            empty="Pick volunteers",
        ),
        error_messages={
            "required": "Pick at least one volunteer.",
            "invalid_choice": "Someone you picked can no longer be emailed from here. "
            "Check who is selected.",
        },
    )
    subject = forms.CharField(max_length=255)
    html_body = forms.CharField(
        label="Message",
        widget=forms.Textarea(
            attrs={"rows": 10, "data-rich-text": "true", "data-placeholder": "Write the email…"}
        ),
    )
    #: Names this one email, so a second click on Send sends it once.
    key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)

    def __init__(self, *args, people, **kwargs):
        super().__init__(*args, **kwargs)
        self.people = people
        groups: dict[str, list] = {}
        for person in people:
            groups.setdefault(person.standing, []).append((person.pk, person.full_name))
        self.fields["to"].choices = [(PickGroup(name), rows) for name, rows in groups.items()]
        if any(is_closed(person) for person in people):
            self.fields["to"].help_text = ONE_BY_ONE

    def clean_to(self):
        picked = self.cleaned_data["to"]
        if len(picked) > 1 and any(is_closed(p) for p in self.people if p.pk in picked):
            raise forms.ValidationError(ONE_BY_ONE)
        return picked

    def clean_html_body(self):
        html = sanitize_host_html(self.cleaned_data["html_body"])
        if not strip_tags(html).strip():
            raise forms.ValidationError("Write the email.")
        return html

    def clean(self):
        cleaned = super().clean()
        for name in ("subject", "html_body"):
            text = cleaned.get(name, "")
            if unknown := unknown_values(text):
                wrong = ", ".join(f"${{{value}}}" for value in unknown)
                right = ", ".join(f"${{{value}}}" for value in VALUES)
                self.add_error(
                    name, f"An email to volunteers cannot fill in {wrong}. It can fill in {right}."
                )
            if links := localhost_links(text):
                self.add_error(name, f"Nobody else can open this link: {', '.join(links)}")
        return cleaned

    def recipients(self) -> list:
        picked = set(self.cleaned_data["to"])
        return [person for person in self.people if person.pk in picked]
