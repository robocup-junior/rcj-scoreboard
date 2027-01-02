"""The upload of a visa invitation letter (``core.views.visa_letters``)."""

from django import forms
from django.core.validators import FileExtensionValidator
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.people.visa_letters import MAX_FILE_MB

NOT_PDF = _("The letter must be a PDF file.")


class VisaLetterForm(forms.Form):
    letter = forms.FileField(
        label=_("Letter (PDF)"),
        validators=[FileExtensionValidator(["pdf"], NOT_PDF)],
        error_messages={"required": _("Choose the letter first.")},
    )

    def clean_letter(self):
        letter = self.cleaned_data["letter"]
        if letter.size > MAX_FILE_MB * 1024 * 1024:
            raise forms.ValidationError(
                gettext("The letter is too large (max %(limit)s MB).") % {"limit": MAX_FILE_MB}
            )
        # A photo or a Word file renamed to .pdf opens nowhere.
        if not letter.read(5).startswith(b"%PDF-"):
            raise forms.ValidationError(NOT_PDF)
        letter.seek(0)
        return letter
