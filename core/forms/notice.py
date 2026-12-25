"""The tournament's own privacy notice on Volunteer applications, Settings."""

from django import forms

from core.concurrency import FORM_STALE, TokenFormMixin
from core.forms.translations import TranslationsMixin
from core.people.consent import NOTICE_MAX, PrivacyNotice, clean_text, own_notice, save_notice


class NoticeForm(TranslationsMixin, TokenFormMixin, forms.Form):
    """The text and its translations. Every save is a new row (``core.people.consent``), so the
    token is the row the page showed."""

    token_required = False
    use_version = False
    translated_fields = ("body",)
    body = forms.CharField(
        label="This tournament's own text",
        required=False,
        max_length=NOTICE_MAX,
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text="Plain text. Line breaks are kept.",
    )

    def __init__(self, data=None, *, tournament):
        # Measured as it is stored: the browser counts a line break as one character (the
        # field's maxlength) but sends two.
        if data is not None:
            data = {name: clean_text(value) for name, value in data.items()}
        self.tournament = self.instance = tournament
        self.notice = own_notice(tournament)
        super().__init__(data, initial={"body": self.notice.body})
        self.add_translations(tournament, self.notice)

    def token_values(self, obj):
        return {"notice": own_notice(obj).pk}

    def conflict_message(self, obj, changed):
        return FORM_STALE

    def save(self, *, by):
        """The new row, or None when nothing changed."""
        body = self.cleaned_data["body"]
        new = PrivacyNotice(
            tournament=self.tournament, body=body, translations=self.notice.translations
        )
        return save_notice(self.tournament, body, by=by, translations=self.merged_translations(new))
