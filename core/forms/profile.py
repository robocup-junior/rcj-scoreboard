"""The questions about a person that the volunteer form and their profile share, and the
profile's own form (``core.people.profile``)."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.concurrency import posted_token_matches, snapshot_token
from core.forms.dietary import clean_dietary, dietary_fields, fill_dietary_text
from core.forms.past_tournaments import PastTournamentsField
from core.forms.spoken import SpokenLanguagesField
from core.people.models import EnglishLevel, Person
from core.people.profile import ANSWERS, NAMES, profile_answers
from core.regions import home_region_choices
from core.web.widgets import PickList

#: The English levels in the volunteer's words; staff read the short names (``EnglishLevel``).
ENGLISH_LEVELS = (
    (EnglishLevel.NONE, _("Not at all")),
    (EnglishLevel.BASIC, _("I understand but I am not comfortable speaking")),
    (EnglishLevel.INTERMEDIATE, _("I can hold a basic conversation")),
    (EnglishLevel.FLUENT, _("I speak English very well")),
    (EnglishLevel.NATIVE, _("I am a native speaker")),
)


class AboutYouFields(forms.Form):
    first_name = forms.CharField(
        label=_("First name"),
        max_length=100,
        error_messages={"required": _("Enter your first name.")},
    )
    last_name = forms.CharField(
        label=_("Last name"),
        max_length=100,
        error_messages={"required": _("Enter your last name.")},
    )
    gender = Person._meta.get_field("gender").formfield(
        label=_("Gender"), widget=PickList(single=True, label=_("Gender"))
    )
    region = Person._meta.get_field("region").formfield(
        label=_("Region"), widget=PickList(single=True, rows=8, label=_("Region")), help_text=""
    )
    age = forms.IntegerField(
        label=pgettext_lazy("a person's age", "Age"),
        required=False,
        validators=Person._meta.get_field("age").validators,
        widget=forms.NumberInput(attrs={"data-field-short": ""}),
    )
    english_proficiency = forms.ChoiceField(
        required=False,
        label=_("How well do you speak English?"),
        choices=[("", "---------"), *ENGLISH_LEVELS],
        widget=PickList(single=True, label=_("How well do you speak English?")),
    )
    tshirt_size = Person._meta.get_field("tshirt_size").formfield(
        label=_("T-shirt size"), widget=PickList(single=True, label=_("T-shirt size"))
    )
    languages = SpokenLanguagesField(
        required=False,
        label=_("What other languages do you speak?"),
        widget=PickList(noun=pgettext_lazy("after a number", "languages selected"), rows=8),
        help_text=_("Every language you speak besides English."),
    )
    past_tournaments = PastTournamentsField()
    about = forms.CharField(
        label=_("Your robotics history"),
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text=_(
            "Tell us about your history with robotics, for example as a competitor, mentor or "
            "volunteer. Each application asks why you want to volunteer there."
        ),
        error_messages={"required": _("Tell us about your history with robotics.")},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        region = self.fields["region"]
        region.choices = home_region_choices(region.choices)


class ProfileForm(AboutYouFields):
    field_order = (*NAMES, *ANSWERS)
    token = forms.CharField(required=False, widget=forms.HiddenInput)
    birth_year = forms.IntegerField(
        label=_("Year of birth"),
        required=False,
        widget=forms.NumberInput(attrs={"data-field-short": "", "autocomplete": "bday-year"}),
        help_text=_("Applications work out your age from it, and ask you to check it."),
    )
    age = None  # asked by each application, for its first day

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.update(dietary_fields(own=True))
        self.initial = dict(self.initial)
        fill_dietary_text(self)
        self.fields["region"].required = True
        self.order_fields(self.field_order)
        self.fields["languages"].offer_stored(self.initial.get("languages", ""))

    def clean(self):
        cleaned = super().clean()
        clean_dietary(self, cleaned)
        return cleaned

    def clean_birth_year(self):
        """The ages an application takes: 10 to 120."""
        year, now = self.cleaned_data["birth_year"], timezone.localdate().year
        if year is not None and not now - 120 <= year <= now - 10:
            raise forms.ValidationError(_("Enter the year you were born, with four digits."))
        return year

    @staticmethod
    def initial_for(user) -> dict:
        """What the profile page starts with, and the token of exactly these answers."""
        names = {name: getattr(user, name) for name in NAMES}
        answers = {**names, **profile_answers(user)}
        return {**answers, "token": snapshot_token(user, answers)}

    def check_profile(self, user) -> bool:
        """With ``user`` just locked (``lock_account``), before writing or deleting the profile."""
        self.stale = not posted_token_matches(self.initial_for(user)["token"], self.data)
        if self.stale:
            self.add_error(
                None,
                _("Your profile changed since you opened this page. Nothing was saved."),
            )
        return not self.stale
