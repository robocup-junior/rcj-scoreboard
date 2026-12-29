"""The tournament's own privacy notice on Volunteer applications, Settings."""

from django import forms
from django.utils.translation import gettext_lazy as _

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
        label=_("This tournament's own text"),
        required=False,
        max_length=NOTICE_MAX,
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text=_("Plain text. Line breaks are kept."),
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
        # The row the fields show, not one saved since: the view reads it under the write lock.
        return {"notice": self.notice.pk}

    def conflict_message(self, obj, changed):
        author = self.notice.created_by
        if author is None:
            return FORM_STALE
        return _(
            "%(name)s saved this notice since you opened it. "
            "Reload to see the change, then make yours."
        ) % {"name": author.get_full_name() or author}

    def save(self, *, by):
        """The new row, or None when nothing changed."""
        body = self.cleaned_data["body"]
        new = PrivacyNotice(
            tournament=self.tournament, body=body, translations=self.notice.translations
        )
        return save_notice(self.tournament, body, by=by, translations=self.merged_translations(new))
