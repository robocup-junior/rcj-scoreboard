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
    """The one long form of a region: what it is and the five answers its founders give.
    ``user`` is who fills it in; a site admin may name what the founders may not."""

    countries = forms.MultipleChoiceField(
        choices=list(countries),
        widget=PickList(noun="countries selected", noun_one="country selected"),
        help_text="Every country the region covers.",
    )
    leagues = forms.MultipleChoiceField(
        choices=leagues.choices(),
        widget=PickList(noun="leagues selected", noun_one="league selected"),
        help_text="The region needs a confirmed team in each Junior league it names.",
    )

    SECTIONS = (
        ("region", "The region", "", founding.BASIC_FIELDS),
        (
            "answers",
            "Five answers",
            "A site admin reads these to judge the proposal, and they go into the application.",
            founding.ANSWER_FIELDS,
        ),
    )

    class Meta:
        model = Region
        fields = founding.REGION_FIELDS
        labels = {
            "name": "Name of the region",
            "listed_as": "Entry in the scoreboard's list of regions",
            "previous_contact": "Previous contact with RoboCup",
            "motivation": "Why you want to start this region",
            "organizational_affiliation": "Organizational affiliation",
            "institutional_support": "Institutional support",
            "participants": "Participants",
        }
        help_texts = {
            "name": (
                "Regions that already exist, such as Austria or Germany, cannot be started "
                "here. If somebody is already founding a region with this name, you can join "
                "them."
            ),
            "website": "Optional.",
            "listed_as": (
                "Optional for now. The short name the region's tournaments are filed under, in "
                "small letters with hyphens, for example amber-hills. A name that is taken is "
                "refused."
            ),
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
        widgets = {name: forms.Textarea(attrs={"rows": 4}) for name in founding.ANSWER_FIELDS}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if self.instance.pk and not founding.founded_here(self.instance):
            # A region added with its committee was never proposed: nobody answers for it.
            for name in founding.ANSWER_FIELDS:
                del self.fields[name]

    @property
    def sections(self) -> list[dict]:
        """The parts of the long form in page order, for the page and the list at its side:
        ``id`` (the anchor), ``title``, ``text`` and ``fields``."""
        return [
            {"id": key, "title": title, "text": text, "fields": [self[name] for name in names]}
            for key, title, text, names in self.SECTIONS
            if all(name in self.fields for name in names)
        ]

    @property
    def error_fields(self):
        """Fields with an error in page order, for the error summary."""
        fields = [field for section in self.sections for field in section["fields"]]
        return [field for field in fields if field.errors]

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        refusal = founding.name_refusal(name, self.instance, by_admin=self.user.is_superuser)
        if refusal:
            raise forms.ValidationError(refusal)
        return name

    def clean_listed_as(self):
        return self.cleaned_data["listed_as"].lower()

    def clean(self):
        cleaned = super().clean()
        if "listed_as" in cleaned and "countries" in cleaned:
            refusal = founding.listing_refusal(
                cleaned["listed_as"],
                self.instance,
                countries=cleaned["countries"],
                by_admin=self.user.is_superuser,
            )
            if refusal:
                self.add_error("listed_as", refusal)
        return cleaned


class StartForm(RegionForm):
    """ "Start a region": the long form, and below it who the founder is. The account's name
    and the profile's affiliation are asked only where the account does not have them; the
    rest of the profile has its own page."""

    separate = forms.BooleanField(required=False, label="Start a separate region anyway")

    YOU_TEXT = (
        "Your name, affiliation, picture and short bio come from your profile. They are the "
        "same in every region."
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        known = person_fields(self.user)
        names = [] if self.user.get_full_name() else [*profiles.ACCOUNT_FIELDS]
        if not known["affiliation"].initial:
            names.append("affiliation")
        #: The form fields about the founder that the account leaves open, each with the
        #: name it has on the account or its profile.
        self.asked = {f"profile_{name}": name for name in names}
        for field_name, name in self.asked.items():
            self.fields[field_name] = known[name]

    @property
    def person_line(self) -> str:
        """What the account already says about the founder: "Noor Amari, A school"."""
        member = Member(user=self.user)
        return ", ".join(part for part in (self.user.get_full_name(), member.affiliation) if part)

    @property
    def sections(self) -> list[dict]:
        you = {
            "id": "you",
            "title": "You",
            "text": self.YOU_TEXT,
            "fields": [self[name] for name in self.asked],
        }
        return [*super().sections, you]

    def clean(self):
        cleaned = super().clean()
        if (
            not cleaned.get("separate")
            and "name" in cleaned
            and founding.similar_regions(cleaned["name"], cleaned.get("countries", ()))
        ):
            raise forms.ValidationError(
                "A region with this name or in one of these countries is already being "
                "founded. Ask to join it, or tick the box to start a separate region."
            )
        return cleaned

    def save(self, commit=True):
        """Write the region, what the account lacked about the founder and the founder's part
        in the region, all or nothing."""
        cleaned = self.cleaned_data
        return founding.start_region(
            self.user,
            region={name: cleaned[name] for name in founding.REGION_FIELDS},
            person={name: cleaned[field] for field, name in self.asked.items()},
        )


class ReviewForm(forms.Form):
    """A site admin's decision on a region; ``action`` is the button that was pressed."""

    note = forms.CharField(
        required=False,
        label="Note to the founders",
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="The founders read it on the region's page. Needed when you decline.",
    )
    reason = forms.CharField(
        required=False,
        label="Why",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="The founders see this.",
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
        if founding.OVERRULE not in self.open_actions:
            del self.fields["reason"]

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
        if self.action in (founding.CHECK, founding.OVERRULE):
            missing = founding.missing_for_check(self.region)
            refusal = founding.listing_refusal(
                self.region.listed_as,
                self.region,
                countries=self.region.countries,
                by_admin=True,
            )
            if refusal:
                # A declined region does not hold its entry; another region may have named it.
                raise forms.ValidationError(
                    f"{refusal} The founders have to name another entry first."
                )
            if self.action == founding.CHECK and missing:
                raise forms.ValidationError(
                    "The region cannot be marked as checked yet. "
                    f"Still missing: {'; '.join(missing)}. To mark it as checked anyway, "
                    "overrule the check and say why."
                )
            if self.action == founding.OVERRULE and not missing:
                raise forms.ValidationError(
                    "Nothing is missing, so there is nothing to overrule. Mark the region as "
                    "checked."
                )
            if self.action == founding.OVERRULE and not cleaned.get("reason", "").strip():
                self.add_error(
                    "reason",
                    "Say why the region is checked although something is missing.",
                )
        if self.action == founding.DECLINE and not cleaned.get("note", "").strip():
            self.add_error("note", "Say why, so the founders know what to change.")
        if self.action == founding.ACCREDIT and not cleaned.get("accredited_on"):
            self.add_error("accredited_on", "Enter the date the Federation decided.")
        return cleaned
