"""Forms for a region's institutions: registering one and its letter of intent."""

from pathlib import PurePath

from django import forms
from django_countries import countries

from core.concurrency import ModelForm
from core.web.widgets import PickList
from regional import leagues
from regional.forms.founding import add_profile_fields
from regional.models import Institution

#: What a scan of a signed letter may be: the file ending and the content type that goes with it.
SCAN_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
SCAN_MAX_BYTES = 5 * 1024 * 1024


class InstitutionForm(ModelForm):
    country = forms.ChoiceField(widget=PickList(single=True, label="Country"))

    class Meta:
        model = Institution
        fields = ("name", "kind", "country", "website")
        labels = {"name": "Name of the institution"}
        help_texts = {"website": "Optional."}
        widgets = {"kind": PickList(single=True, label="Kind")}

    def __init__(self, *args, region, person=None, **kwargs):
        """``person`` is the account registering the institution when it has no part in the
        region yet; the form then asks who they are."""
        super().__init__(*args, **kwargs)
        self.region = region
        country = self.fields["country"]
        country.choices = [
            pair for pair in countries if not region.countries or pair[0] in region.countries
        ]
        # A single country is the answer; from a longer list nobody's country is guessed.
        country.widget.start_empty = len(country.choices) != 1
        if person is not None:
            add_profile_fields(self, person)

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if self.region.institutions.filter(name__iexact=name).exists():
            raise forms.ValidationError(
                f"{name} is already registered in {self.region.name}. Open it from the "
                "region's page and ask to act for it, or use another name."
            )
        return name


class LetterForm(ModelForm):
    """The letter of intent, as one of the institution's admins signs it."""

    letter_leagues = forms.MultipleChoiceField(
        label="Leagues the institution will take part in",
        widget=PickList(noun="leagues selected", noun_one="league selected"),
    )

    class Meta:
        model = Institution
        fields = ("letter_leagues", "letter_resources", "letter_roadmap", "letter_signed_name")
        labels = {
            "letter_resources": "Resources the institution commits",
            "letter_roadmap": "Roadmap",
            "letter_signed_name": "Full name of the person signing",
        }
        help_texts = {
            "letter_resources": "Rooms, people, time, equipment or money, in your own words.",
            "letter_roadmap": "What the institution plans to do in the region in the next years.",
            "letter_signed_name": "The person who may speak for the institution.",
        }
        widgets = {
            "letter_resources": forms.Textarea(attrs={"rows": 4}),
            "letter_roadmap": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        region = self.instance.region
        self.fields["letter_leagues"].choices = leagues.choices(
            [league for league in leagues.LEAGUES if league.key in region.leagues]
        )
        for name in ("letter_resources", "letter_roadmap", "letter_signed_name"):
            self.fields[name].required = True


class ScanForm(forms.Form):
    """A scan of a letter signed on paper."""

    scan = forms.FileField(
        label="Scan of the signed letter", help_text="PDF, JPEG or PNG, at most 5 MB."
    )
    token = forms.CharField(required=False, widget=forms.HiddenInput)

    def clean_scan(self):
        scan = self.cleaned_data["scan"]
        expected = SCAN_TYPES.get(PurePath(scan.name).suffix.lower())
        if expected is None or scan.content_type != expected:
            raise forms.ValidationError("Upload a PDF, JPEG or PNG file.")
        if scan.size > SCAN_MAX_BYTES:
            raise forms.ValidationError("The file is larger than 5 MB.")
        return scan


class AskForm(forms.Form):
    """A person asks to act for an institution and says who they are there."""

    message = forms.CharField(
        label="Who you are there", max_length=1000, widget=forms.Textarea(attrs={"rows": 3})
    )


class InviteAdminForm(forms.Form):
    """The address of a person invited to act for an institution. Any address is taken: the
    form never looks up whether it has an account."""

    email = forms.EmailField(label="E-mail of another person")
