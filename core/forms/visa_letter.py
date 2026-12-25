"""The upload of a visa invitation letter (``core.views.visa_letters``)."""

from django import forms
from django.core.validators import FileExtensionValidator

from core.people.visa_letters import MAX_FILE_MB


class VisaLetterForm(forms.Form):
    letter = forms.FileField(
        label="Letter (PDF)",
        validators=[FileExtensionValidator(["pdf"], "The letter must be a PDF file.")],
        error_messages={"required": "Choose the letter first."},
    )

    def clean_letter(self):
        letter = self.cleaned_data["letter"]
        if letter.size > MAX_FILE_MB * 1024 * 1024:
            raise forms.ValidationError(f"The letter is too large (max {MAX_FILE_MB} MB).")
        # A photo or a Word file renamed to .pdf opens nowhere.
        if not letter.read(5).startswith(b"%PDF-"):
            raise forms.ValidationError("The letter must be a PDF file.")
        letter.seek(0)
        return letter
