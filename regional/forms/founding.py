"""Forms of the founder path: the proposal, a person's profile and the review."""

from django import forms
from django.core.files.uploadedfile import UploadedFile
from django.forms.models import fields_for_model
from django_countries import countries

from core.concurrency import ModelForm
from core.storage import delete_storage_file_on_commit
from core.web.widgets import PickList
from regional import founding, leagues, profiles
from regional.models import Member, Profile, Region

PROFILE_LABELS = {
    "affiliation": "Your affiliation",
    "bio": "Short bio",
    "contact": "Contact line",
    "contact_public": "Show my contact line on this region's public page",
}
_PROFILE_WIDGETS = {"bio": forms.Textarea(attrs={"rows": 4})}


def person_fields(user) -> dict:
    """The fields a person fills in about themselves, in page order, holding what the account
    and its profile say now."""
    fields = {
        "first_name": forms.CharField(max_length=150, label="First name"),
        "last_name": forms.CharField(max_length=150, label="Last name"),
        **fields_for_model(
            Profile,
            fields=profiles.PROFILE_FIELDS,
            labels=PROFILE_LABELS,
            widgets=_PROFILE_WIDGETS,
        ),
    }
    profile = profiles.of(user)
    for name, field in fields.items():
        field.initial = getattr(user if name in profiles.ACCOUNT_FIELDS else profile, name, "")
    return fields


def add_profile_fields(form, user) -> None:
    """Put the fields about the person on a form that also makes them part of the region."""
    fields = {
        **person_fields(user),
        **fields_for_model(Member, fields=["contact_public"], labels=PROFILE_LABELS),
    }
    for name, field in fields.items():
        form.fields[f"profile_{name}"] = field


def profile_values(cleaned: dict) -> dict:
    return {name: cleaned[f"profile_{name}"] for name in founding.PROFILE_FIELDS}


class JoinForm(ModelForm):
    """Who the person is, and whether this region shows their contact line."""

    class Meta:
        model = Member
        fields = ("contact_public",)
        labels = PROFILE_LABELS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.update(person_fields(self.instance.user))
        self.order_fields(founding.PROFILE_FIELDS)


class ProfileForm(ModelForm):
    """The account's name and its one profile, the same in every region."""

    picture = forms.ImageField(
        required=False,
        widget=forms.FileInput,
        help_text="Optional. JPEG, PNG or WebP, at most 5 MB. Shown next to your name where "
        "you stand as a candidate or sit on a board.",
    )
    remove_picture = forms.BooleanField(required=False, label="Remove my picture")

    class Meta:
        model = Profile
        fields = (*profiles.PROFILE_FIELDS, "picture")
        labels = PROFILE_LABELS
        widgets = _PROFILE_WIDGETS

    def __init__(self, *args, user, **kwargs):
        self.user = user
        kwargs["instance"] = profiles.of(user) or Profile(user=user)
        super().__init__(*args, **kwargs)
        self.has_picture = bool(self.instance.picture)
        if not self.has_picture:
            del self.fields["remove_picture"]
        own = person_fields(user)
        self.fields.update({name: own[name] for name in profiles.ACCOUNT_FIELDS})
        self.order_fields((*profiles.ACCOUNT_FIELDS, *profiles.PROFILE_FIELDS))

    def clean_picture(self):
        picture = self.cleaned_data["picture"]
        if isinstance(picture, UploadedFile):
            profiles.validate_picture(picture)
        return picture

    def save(self, commit=True):
        cleaned = self.cleaned_data
        before = Profile.objects.filter(pk=self.instance.pk).first()
        profile = super().save(commit=False)
        if cleaned.get("remove_picture") and not isinstance(cleaned["picture"], UploadedFile):
            profile.picture = ""
        for name in profiles.ACCOUNT_FIELDS:
            setattr(self.user, name, cleaned[name])
        self.user.save(update_fields=profiles.ACCOUNT_FIELDS)
        profile.save()
        if before and before.picture and before.picture.name != profile.picture.name:
            delete_storage_file_on_commit(before.picture, "regional profile picture")
        return profile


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
            "Your profile, the same in every region. The reviewers and the other founders see "
            "it; the public sees your name and affiliation once you sit on the board.",
            tuple(f"profile_{name}" for name in founding.PROFILE_FIELDS),
        ),
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        add_profile_fields(self, user)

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
        if self.action == founding.CHECK:
            missing = self.region.missing_for_check()
            if missing:
                raise forms.ValidationError(
                    "The region cannot be marked as checked yet. "
                    f"Still missing: {'; '.join(missing)}."
                )
        if self.action == founding.DECLINE and not cleaned.get("note", "").strip():
            self.add_error("note", "Say why, so the founders know what to change.")
        if self.action == founding.ACCREDIT and not cleaned.get("accredited_on"):
            self.add_error("accredited_on", "Enter the date the Federation decided.")
        return cleaned
