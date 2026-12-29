"""A volunteer's own profile (issue #848): the answers about themselves that a new application
starts with. It belongs to the account, not to a tournament, so archiving a tournament leaves it.

It is only kept for someone who wants that: they save the profile page, or send a new
application with "Retain my data" ticked (:func:`keep_answers`). An application already sent
keeps its own answers whatever happens here. The names are the account's own.

Lives beside ``core.models`` like ``core.people.consent``.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import models

from core.people.models import Person
from core.regions import region_choices

#: The answers a profile and an application share, under the same names on both.
ANSWERS = (
    "gender",
    "region",
    "age",
    "english_proficiency",
    "languages",
    "past_tournaments",
    "tshirt_size",
)
NAMES = ("first_name", "last_name")


class VolunteerProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="volunteer_profile"
    )
    gender = models.CharField(max_length=10, choices=Person.Gender.choices, blank=True, default="")
    region = models.CharField(max_length=50, choices=region_choices, blank=True, default="")
    age = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=Person._meta.get_field("age").validators
    )
    english_proficiency = models.CharField(
        max_length=12, choices=Person.English.choices, blank=True, default=""
    )
    languages = models.CharField(max_length=200, blank=True, default="")
    past_tournaments = models.JSONField(default=list, db_default=[], blank=True)
    tshirt_size = models.CharField(
        max_length=4, choices=Person.TShirt.choices, blank=True, default=""
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Profile of user {self.user_id}"  # not translated


def lock_account(user):
    """The account's row, locked, so that two writers of its profile take turns. ``no_key``: two
    applications that both already point at the account must not wait for each other."""
    return get_user_model().objects.select_for_update(no_key=True).get(pk=user.pk)


def profile_of(user) -> VolunteerProfile | None:
    return VolunteerProfile.objects.filter(user=user).first()


def profile_answers(user) -> dict:
    """What ``user``'s profile answers, as form initial values; empty without a profile or
    when signed out."""
    profile = profile_of(user) if user.is_authenticated else None
    return {name: getattr(profile, name) for name in ANSWERS} if profile else {}


def save_profile(user, answers) -> None:
    """Store ``answers`` (names and :data:`ANSWERS`); one that is left out stays as it is.
    The caller holds :func:`lock_account`."""
    profile = profile_of(user) or VolunteerProfile(user=user)
    for name in ANSWERS:
        if name in answers:
            setattr(profile, name, answers[name])
    profile.save()
    names = [name for name in NAMES if name in answers]
    for name in names:
        setattr(user, name, answers[name])
    user.save(update_fields=names)


def keep_answers(user, answers) -> None:
    """After a new application: its answers become the profile's, if there is a profile or the
    volunteer asked to keep their data. One filled in signed out did not show the profile: it
    changes the profile only when they asked, and a question left blank keeps its answer there."""
    lock_account(user)
    keep = answers.get("retain_data")
    if answers.get("filled_in_signed_out"):
        answers = {name: value for name, value in answers.items() if value not in (None, "", [])}
    else:
        keep = keep or VolunteerProfile.objects.filter(user=user).exists()
    if keep:
        save_profile(user, answers)
