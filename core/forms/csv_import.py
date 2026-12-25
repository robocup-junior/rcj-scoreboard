"""The upload forms of the team, people and referee imports. They check the upload only; the rows
are counted when the file is read (``core.importing.read_table``)."""

from django import forms

from core.importing import MAX_ROWS


class ImportFileField(forms.FileField):
    def clean(self, data, initial=None):
        upload = super().clean(data, initial)
        if upload.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.", params={"size": upload.size}
            )
        return upload


class CsvUploadForm(forms.Form):
    csv_file = ImportFileField(
        label="CSV file",
        help_text=(
            f"UTF-8 CSV with a header row. Max 1 MB, {MAX_ROWS} lines "
            "(a team with several contacts takes one line per contact)."
        ),
    )


class RefereeImportUploadForm(forms.Form):
    file = ImportFileField(
        label="CSV or JSON file",
        help_text=f"UTF-8 CSV with a header row, or a JSON array. Max 1 MB, {MAX_ROWS} rows.",
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if not upload.name.lower().endswith((".csv", ".json")):
            raise forms.ValidationError("Upload a CSV or JSON file (.csv or .json).")
        return upload
