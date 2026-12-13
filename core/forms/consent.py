"""The "Your data" card of a volunteer application: the privacy notice to confirm and the two
opt-in boxes (``core.people.consent``). The same three fields are the volunteer's own page."""

from django import forms

from core.people.consent import (
    BOXES_HELP,
    OTHER_EVENTS_LABEL,
    RETAIN_LABEL,
    confirmed_current,
    current_notice,
)

#: The tick under the notice. It is asked when the application is sent, so a draft never keeps it.
NOTICE_FIELD = "privacy_notice"
BOX_FIELDS = ("retain_data", "other_events")


def _box(label: str) -> forms.BooleanField:
    return forms.BooleanField(
        required=False,
        label=label,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


class ConsentFieldsMixin:
    """Adds the notice tick and the two boxes to a form.

    ``notice`` is the text the tournament shows now (None: it has none, and nothing is
    confirmed). The tick is left out once the person confirmed that text
    (``notice_confirmed_at`` says when). It is required of someone who has no application here
    yet; someone who has one is never held up by it.
    """

    notice = None
    notice_confirmed_at = None
    boxes_help = BOXES_HELP

    def add_consent_fields(self, tournament, person=None) -> None:
        self.notice = current_notice(tournament)
        if person is not None and confirmed_current(person, self.notice):
            self.notice_confirmed_at = person.privacy_notice_at
        elif self.notice is not None:
            self.fields[NOTICE_FIELD] = forms.BooleanField(
                required=person is None,
                label="I have read this privacy notice",
                widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                error_messages={"required": "Confirm that you have read the privacy notice."},
            )
        self.fields["retain_data"] = _box(RETAIN_LABEL)
        self.fields["other_events"] = _box(OTHER_EVENTS_LABEL)
        if person is not None:
            # Their stored answers, so sending the form again withdraws nothing by accident.
            self.initial.setdefault("retain_data", person.retain_data_at is not None)
            self.initial.setdefault("other_events", person.other_events_at is not None)

    def consent_answers(self) -> dict:
        """What was answered, as :func:`core.people.consent.record_answers` takes it."""
        data = self.cleaned_data
        return {
            "notice": self.notice if data.get(NOTICE_FIELD) else None,
            "retain": data["retain_data"],
            "other_events": data["other_events"],
        }


class ConsentForm(ConsentFieldsMixin, forms.Form):
    """The volunteer's own "Your data" page: the same fields for the person they already are."""

    def __init__(self, *args, tournament, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_consent_fields(tournament, person)
