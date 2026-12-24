"""The "Your data" card of a volunteer application: the privacy notice to confirm and the two
opt-in boxes (``core.people.consent``). The same three fields are the volunteer's own page."""

from django import forms
from django.utils.translation import pgettext

from core.people.consent import (
    BOXES_HELP,
    OTHER_EVENTS_LABEL,
    RETAIN_LABEL,
    confirmed_current,
    current_notice,
    notice_token,
    read_language,
    shown_text,
)

#: The tick under the notice. It is asked when the application is sent, so a draft never keeps it.
NOTICE_FIELD = "privacy_notice"
#: Posted beside the tick: the token of the words the page showed (``notice_token``).
NOTICE_SHOWN = "shown_notice"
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
    (``notice_confirmed_at`` says when). Otherwise it is shown, and sending an application
    (``tick_required``) needs it from everyone, whether they are new here or already have a
    record (by account, by e-mail, or added by an organizer). The person is told when the text
    changed since they confirmed it (``notice_earlier_at``).
    """

    notice = None
    notice_confirmed_at = None
    notice_earlier_at = None
    boxes_help = BOXES_HELP

    def add_consent_fields(self, tournament, person=None, *, tick_required: bool = True) -> None:
        self.notice = current_notice(tournament)
        if person is not None and confirmed_current(person, self.notice):
            self.notice_confirmed_at = person.privacy_notice_at
        elif self.notice is not None:
            if person is not None:
                self.notice_earlier_at = person.privacy_notice_at
            self.fields[NOTICE_FIELD] = forms.BooleanField(
                required=tick_required,
                label=pgettext("consent", "I have read and accept the privacy notice"),
                widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                error_messages={
                    "required": pgettext(
                        "consent",
                        "Confirm that you have read and accept the privacy notice.",
                    )
                },
            )
        self.fields["retain_data"] = _box(RETAIN_LABEL)
        self.fields["other_events"] = _box(OTHER_EVENTS_LABEL)
        if person is not None:
            # Their stored answers, so sending the form again withdraws nothing by accident.
            self.initial.setdefault("retain_data", person.retain_data_at is not None)
            self.initial.setdefault("other_events", person.other_events_at is not None)

    @property
    def notice_text(self) -> str:
        """The notice in the reader's language."""
        return shown_text(self.notice)

    @property
    def notice_token(self) -> str:
        return notice_token(self.notice, read_language(self.notice))

    def clean_privacy_notice(self) -> bool:
        """A tick confirms the words the page showed. Sent without their token, or from a page
        that showed other words (the notice was changed while it was open), it confirms
        nothing: the form comes back with the text it shows now."""
        ticked = self.cleaned_data[NOTICE_FIELD]
        if ticked and self.data.get(self.add_prefix(NOTICE_SHOWN)) != self.notice_token:
            raise forms.ValidationError(
                pgettext(
                    "consent",
                    "The privacy notice changed while you had this page open. Read it again and "
                    "confirm it.",
                )
            )
        return ticked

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
        # Only sending an application needs the tick; here ticking it is how they confirm.
        self.add_consent_fields(tournament, person, tick_required=False)

    def withdraw_only(self) -> bool:
        """Make the form one that can only withdraw (an archived tournament is read-only): the
        tick goes, and a box that is not ticked cannot be. Returns whether the post asked for
        one of those."""
        tick = self.fields.pop(NOTICE_FIELD, None)
        asked = tick is not None and bool(self.data.get(self.add_prefix(NOTICE_FIELD)))
        for name in BOX_FIELDS:
            if not self.initial[name]:
                self.fields[name].disabled = True
                asked = asked or bool(self.data.get(self.add_prefix(name)))
        return asked
