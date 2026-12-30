"""A volunteer's own profile (issue #848): the answers about themselves that a new application
takes over, so it only asks what the profile does not answer (``core.forms.join``). It belongs to the account, not to a tournament, so archiving a tournament leaves it.

It is only kept for someone who wants that: they save the profile page, or send a new
application with "Retain my data" ticked (:func:`keep_answers`). An application already sent
keeps its own answers whatever happens here. The names are the account's own.

Lives beside ``core.models`` like ``core.people.consent``.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from core.people.models import Person
from core.regions import region_choices

#: The answers a profile and an application share, under the same names on both.
ANSWERS = (
    "gender",
    "region",
    "birth_year",
    "english_proficiency",
    "languages",
    "past_tournaments",
    "tshirt_size",
    "dietary",
    "dietary_note",
    "other_limitations",
    "about",
)
NAMES = ("first_name", "last_name")
#: Asked together, and only by some tournaments: answered once ``dietary`` is not None.
DIETARY_ANSWERS = ("dietary", "dietary_note", "other_limitations")


class VolunteerProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="volunteer_profile"
    )
    gender = models.CharField(max_length=10, choices=Person.Gender.choices, blank=True, default="")
    region = models.CharField(max_length=50, choices=region_choices, blank=True, default="")
    #: Not an age, which goes out of date. An application asks the age on the tournament's first
    #: day, filled in from this (:func:`age_at`).
    birth_year = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1900), MaxValueValidator(2100)]
    )
    english_proficiency = models.CharField(
        max_length=12, choices=Person.English.choices, blank=True, default=""
    )
    languages = models.CharField(max_length=200, blank=True, default="")
    past_tournaments = models.JSONField(default=list, db_default=[], blank=True)
    tshirt_size = models.CharField(
        max_length=4, choices=Person.TShirt.choices, blank=True, default=""
    )
    #: Read only by the organizers, the LOC and those who manage all volunteers. None: they never
    #: answered this and the two below, so an application that needs them asks (an empty list
    #: says "none").
    dietary = models.JSONField(null=True, blank=True, default=None)
    dietary_note = models.CharField(max_length=200, blank=True, default="", db_default="")
    other_limitations = models.TextField(
        "Special requirements", blank=True, default="", db_default=""
    )
    #: Their history with robotics. Why they volunteer is asked by each application.
    about = models.TextField(blank=True, default="", db_default="", max_length=2000)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Profile of user {self.user_id}"


def profile_with_names(user, answers) -> dict | None:
    """``answers`` of the profile with the account's names; None without a profile."""
    return {**answers, **{name: getattr(user, name) for name in NAMES}} if answers else None


def lock_account(user):
    """The account's row, locked, so that two writers of its profile take turns. ``no_key``: two
    applications that both already point at the account must not wait for each other."""
    return get_user_model().objects.select_for_update(no_key=True).get(pk=user.pk)


def profile_of(user) -> VolunteerProfile | None:
    return VolunteerProfile.objects.filter(user=user).first()


def profile_answers(user) -> dict:
    """What ``user``'s profile answers, as form initial values; empty without a profile or
    when signed out. The dietary questions are left out until they were answered."""
    profile = profile_of(user) if user.is_authenticated else None
    if profile is None:
        return {}
    open_ones = DIETARY_ANSWERS if profile.dietary is None else ()
    return {name: getattr(profile, name) for name in ANSWERS if name not in open_ones}


def age_at(birth_year, day) -> int | None:
    """The age reached in the year of ``day``: a year too high before that year's birthday, so
    the application shows it to be checked."""
    return day.year - birth_year if birth_year and day else None


def application_start(user, tournament) -> dict:
    """What a new application at ``tournament`` starts with from ``user``'s profile."""
    answers = profile_answers(user)
    if answers:
        answers["age"] = age_at(answers.pop("birth_year"), tournament.start_date)
    return answers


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


def keep_answers(user, answers, *, day=None) -> None:
    """After a new application: its answers become the profile's, if there is a profile or the
    volunteer asked to keep their data. One filled in signed out showed neither the profile nor
    that box, so it changes nothing. A question left blank keeps its answer there.
    The age is the one on ``day``; it gives a missing year of birth and never corrects one."""
    if answers.get("filled_in_signed_out"):
        return
    lock_account(user)
    profile = profile_of(user)
    answers = dict(answers)
    if day and answers.get("age") and not (profile and profile.birth_year):
        answers["birth_year"] = day.year - answers["age"]
    keep = answers.get("retain_data") or profile is not None
    if profile is not None:
        # The first dietary answer counts when it is "none" too.
        first = ("dietary",) if profile.dietary is None else ()
        answers = {
            name: value
            for name, value in answers.items()
            if value not in (None, "", []) or name in first
        }
    if keep:
        save_profile(user, answers)
