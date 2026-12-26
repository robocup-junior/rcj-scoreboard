"""Forms of the founder path: the proposal, profiles, institutions, letters, teams, the review."""

from pathlib import PurePath

from django import forms
from django.forms.models import fields_for_model
from django_countries import countries

from core.concurrency import ModelForm
from core.web.widgets import PickList
from regional import founding, leagues
from regional.models import Institution, Member, Region, StandInTeam

PROFILE_LABELS = {
    "name": "Your name",
    "affiliation": "Your affiliation",
    "bio": "Short bio",
    "contact": "Contact line",
    "contact_public": "Show my contact line publicly",
}
_PROFILE_WIDGETS = {"bio": forms.Textarea(attrs={"rows": 4})}

#: What a scan of a signed letter may be: the file ending and the content type that goes with it.
SCAN_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
SCAN_MAX_BYTES = 5 * 1024 * 1024


def add_profile_fields(form) -> None:
    """Put the profile fields on a form that also creates the person's profile."""
    fields = fields_for_model(
        Member, fields=founding.PROFILE_FIELDS, labels=PROFILE_LABELS, widgets=_PROFILE_WIDGETS
    )
    for name, field in fields.items():
        form.fields[f"profile_{name}"] = field


def profile_values(cleaned: dict) -> dict:
    return {name: cleaned[f"profile_{name}"] for name in founding.PROFILE_FIELDS}


class ProfileForm(ModelForm):
    class Meta:
        model = Member
        fields = founding.PROFILE_FIELDS
        labels = PROFILE_LABELS
        widgets = _PROFILE_WIDGETS


class RegionForm(ModelForm):
    """What a region is and the five answers its founders give."""

    countries = forms.MultipleChoiceField(
        choices=list(countries),
        widget=PickList(noun="countries selected", noun_one="country selected"),
        help_text="Every country the region covers.",
    )
    leagues = forms.MultipleChoiceField(
        choices=leagues.choices(),
        widget=PickList(noun="leagues selected", noun_one="league selected"),
        help_text="The leagues the region plans to take part in.",
    )

    class Meta:
        model = Region
        fields = founding.REGION_FIELDS
        labels = {
            "name": "Name of the region",
            "previous_contact": "Previous contact with RoboCup",
            "motivation": "Why you want to start this region",
            "organizational_affiliation": "Organizational affiliation",
            "institutional_support": "Institutional support",
            "participants": "Participants",
        }
        help_texts = {
            "website": "Optional.",
            "previous_contact": (
                "Tournaments you took part in or helped run, and people in RoboCup you have "
                "worked with."
            ),
            "motivation": "What a regional committee would change for the teams in the region.",
            "organizational_affiliation": "The organizations the founders belong to or act for.",
            "institutional_support": (
                "Schools, universities, sponsors or authorities that back the region, and how."
            ),
            "participants": (
                "Who is involved now, and how many teams and people you expect in the first years."
            ),
        }
        widgets = {name: forms.Textarea(attrs={"rows": 4}) for name in founding.REGION_FIELDS[4:]}


class StartForm(RegionForm):
    """The proposal and the founder's own profile, in the sections the page shows."""

    separate = forms.BooleanField(required=False, label="Start a separate region anyway")

    SECTIONS = (
        (
            "The region",
            "What the region is called, where it is and what it plays. You can change all of "
            "this later.",
            founding.REGION_FIELDS[:4],
        ),
        (
            "Five questions",
            "The site admins read these answers to judge whether the proposal is credible, and "
            "the Federation reads them when the region applies for accreditation.",
            founding.REGION_FIELDS[4:],
        ),
        (
            "About you",
            "Your profile in this region. The reviewers and the other founders see it; the "
            "public sees your name and affiliation once you sit on the board.",
            tuple(f"profile_{name}" for name in founding.PROFILE_FIELDS),
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        add_profile_fields(self)

    @property
    def sections(self):
        return [
            (title, text, [self[name] for name in names]) for title, text, names in self.SECTIONS
        ]

    @property
    def error_fields(self):
        """Fields with an error in page order, for the error summary."""
        fields = [field for _, _, section in self.sections for field in section]
        return [field for field in fields if field.errors]


class InstitutionForm(ModelForm):
    country = forms.ChoiceField(widget=PickList(single=True, label="Country"))

    class Meta:
        model = Institution
        fields = ("name", "kind", "country", "website")
        labels = {"name": "Name of the institution"}
        help_texts = {"website": "Optional."}
        widgets = {"kind": PickList(single=True, label="Kind")}

    def __init__(self, *args, region, with_profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.region = region
        country = self.fields["country"]
        country.choices = [
            pair for pair in countries if not region.countries or pair[0] in region.countries
        ]
        # A single country is the answer; from a longer list nobody's country is guessed.
        country.widget.start_empty = len(country.choices) != 1
        if with_profile:
            add_profile_fields(self)

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if self.region.institutions.filter(name__iexact=name).exists():
            raise forms.ValidationError(
                f"{name} is already registered in {self.region.name}. Ask its account to sign "
                "the letter, or use another name."
            )
        return name


class LetterForm(ModelForm):
    """The letter of intent, as the institution's account signs it."""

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


class TeamForm(ModelForm):
    league = forms.ChoiceField(widget=PickList(single=True, label="League"))

    class Meta:
        model = StandInTeam
        fields = ("name", "league", "institution")
        labels = {"name": "Team name"}
        help_texts = {
            "institution": "Its account confirms that the team belongs to the institution."
        }
        widgets = {"institution": PickList(single=True, label="Institution")}

    def __init__(self, *args, region, with_profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["league"].choices = [
            (league.key, leagues.league_name(league.key))
            for league in leagues.JUNIOR_LEAGUES
            if league.key in region.leagues
        ]
        self.fields["institution"].queryset = region.institutions.all()
        if with_profile:
            add_profile_fields(self)

    def clean(self):
        cleaned = super().clean()
        taken = StandInTeam.objects.filter(
            institution=cleaned.get("institution"),
            league=cleaned.get("league"),
            name__iexact=cleaned.get("name", ""),
        )
        if taken.exists():
            self.add_error(
                "name", "This institution already has a team of that name in the league."
            )
        return cleaned


class ReviewForm(forms.Form):
    """A site admin's decision on a region; ``action`` is the button that was pressed."""

    note = forms.CharField(
        required=False,
        label="Note to the founders",
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="The founders read it on the region's page. Needed when you decline.",
    )
    accredited_on = forms.DateField(
        required=False,
        label="Date of the Federation's decision",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    token = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, region, action="", **kwargs):
        super().__init__(*args, **kwargs)
        self.region = region
        self.action = action
        if founding.ACCREDIT not in self.open_actions:
            del self.fields["accredited_on"]

    @property
    def open_actions(self) -> list[str]:
        return [
            action
            for action, states in founding.REVIEW_ACTIONS.items()
            if self.region.state in states
        ]

    def clean(self):
        cleaned = super().clean()
        if self.action not in self.open_actions:
            raise forms.ValidationError("Choose one of the actions below.")
        if self.action == founding.LET_IN:
            missing = self.region.missing_for_admission()
            if missing:
                raise forms.ValidationError(
                    f"The region cannot be let in yet. Still missing: {'; '.join(missing)}."
                )
        if self.action == founding.DECLINE and not cleaned.get("note", "").strip():
            self.add_error("note", "Say why, so the founders know what to change.")
        if self.action == founding.ACCREDIT and not cleaned.get("accredited_on"):
            self.add_error("accredited_on", "Enter the date the Federation decided.")
        return cleaned
