"""People: one record per human per tournament (volunteers, applicants, ...), the
tournament's one role list, and the roles people were assigned.

Roles belong to the tournament's own ``core.League`` rows (or to none: general roles). Every
tournament has the built-in roles (``core.people.builtin_roles.ensure_builtin_roles``): one carrying each
permission set of ``core.roles.ROLES`` and the soccer "Referee" role; hosts add their own. A
role whose ``permission`` names a permission set gives its approved holders that set
(``core.people.service``); the assignments are the only place permissions come from.

Lives beside ``core.models`` (which imports it, so Django registers these under the
``core`` app label) only to keep that module readable. FKs are declared as strings so
this module never imports ``core.models`` back at import time.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxLengthValidator,
    MaxValueValidator,
    MinValueValidator,
)
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from django_countries.fields import CountryField

from core.people import past_tournaments as past
from core.people.spoken import language_names
from core.regions import GLOBAL, NOT_LISTED, REGIONS, region_choices
from core.roles import ROLES, Sport


def league_type_choices():
    """``League.Type``, read lazily: ``core.models`` imports this module."""
    from core.models import League

    return League.Type.ordered_choices()


class EnglishLevel(models.TextChoices):
    NONE = "none", pgettext_lazy("English level", "None")
    BASIC = "basic", pgettext_lazy("English level", "Basic")
    INTERMEDIATE = "intermediate", pgettext_lazy("English level", "Intermediate")
    FLUENT = "fluent", pgettext_lazy("English level", "Fluent")
    NATIVE = "native", pgettext_lazy("English level", "Native")

    @property
    def stored_name(self) -> str:
        """The English name, which qualifications store and compare in any language."""
        return self.value.capitalize()


class Role(models.Model):
    """A role a person can prefer or be assigned (Maze Judge, Registration Desk, ...).

    ``league`` may be NULL: those are general roles (registration desk, IT, ...) that
    exist without picking a league, which is what makes a person record usable for
    access control alone. ``permission`` optionally ties the role to one fixed set of
    permissions (a key of :data:`core.roles.ROLES`); ``is_referee`` marks soccer roles
    whose holders referee.
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="roles"
    )
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="roles",
        help_text="Leave empty for a general role that belongs to no league.",
    )
    sport = models.CharField(
        max_length=10,
        choices=[(s.value, s.label) for s in Sport],
        blank=True,
        help_text="Empty for a role of no sport. A league role takes its league's sport.",
    )
    name = models.CharField(max_length=60)
    position = models.PositiveIntegerField(
        default=0, help_text="Display order within the league (low first)."
    )
    permission = models.CharField(
        max_length=40,
        blank=True,
        help_text="Empty, or the key of the fixed permission set this role holds.",
    )
    is_referee = models.BooleanField(default=False)
    description = models.TextField(
        blank=True,
        default="",
        help_text="Shown with the role wherever people choose or are given it.",
    )
    #: The texts in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    acceptance_template = models.ForeignKey(
        "core.MailTemplate",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The text an accepted volunteer gets for this role; empty: the default text.",
    )
    accommodation_block = models.ForeignKey(
        "core.AccommodationBlock",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="roles",
        help_text="The beds its volunteers sleep in (Accommodation); empty: the default block.",
    )
    # db_default: code that doesn't know this column (the previous release) can still add roles
    # (docs/deploy.md).
    on_volunteer_form = models.BooleanField(
        "Offered on the volunteer form", default=True, db_default=True
    )
    checks_in = models.BooleanField(
        "Can check volunteers in",
        default=False,
        db_default=False,
        help_text="Whoever has this role opens the page Check-in, checks volunteers in and gives "
        "them their food vouchers. They see no contact details.",
    )
    emails_volunteers = models.BooleanField(
        "Can email volunteers",
        default=False,
        db_default=False,
        help_text="Whoever has this role writes to every accepted volunteer on the page Email "
        "volunteers. Only the organizers and the LOC can give someone a role with this ticked.",
    )

    class Meta:
        # nulls_first pinned explicitly so SQLite and PostgreSQL order alike: general
        # roles (no league) sort ahead of league-bound ones.
        ordering = [
            models.F("league__order").asc(nulls_first=True),
            "league__name",
            "position",
            "name",
            "id",
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "league", "name"],
                condition=models.Q(league__isnull=False),
                name="core_role_league_name_uniq",
                violation_error_message="This league already has a role with that name.",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=models.Q(league__isnull=True),
                name="core_role_general_name_uniq",
                violation_error_message="There is already a general role with that name.",
            ),
        ]

    def __str__(self):
        return self.label

    @property
    def label(self) -> str:
        """``RMZ Judge``: the league's short name in front; general roles stay bare."""
        return f"{self.league.abbrev} {self.name}" if self.league_id else self.name

    @property
    def decided_by_sport(self) -> str:
        """The sport whose committee decides on this role (its own, else its league's), ``""``
        for a role of no sport."""
        return self.sport or (self.league.league_type if self.league_id else "")

    def clean(self):
        super().clean()
        errors = {}
        if self.league_id is not None and self.tournament_id is not None:
            if self.league.tournament_id != self.tournament_id:
                errors["league"] = "League must belong to the same tournament."
            elif self.sport != self.league.league_type:
                errors["sport"] = "A league role takes its league's sport."
        if self.permission:
            permission = ROLES.get(self.permission)
            if permission is None:
                errors["permission"] = "Unknown permission set."
            elif permission.sport != self.sport:
                errors["permission"] = "The permission set belongs to another sport."
        for right in ("checks_in", "emails_volunteers"):
            if getattr(self, right) and (self.permission or self.is_referee):
                errors[right] = "Only a tournament's own roles can be given this."
        if self.is_referee and self.sport != Sport.SOCCER:
            errors["is_referee"] = "Only soccer roles can be referee roles."
        if errors:
            raise ValidationError(errors)


#: The ``role_name`` of a refereeing wish; its ``league`` is the league's name.
REFEREE_WISH = "Referee"
#: The ``role_name`` of a league an applicant picked without offering to referee.
VOLUNTEER_WISH = "Volunteer"
_LEAGUE_PICKS = (REFEREE_WISH, VOLUNTEER_WISH)


def validate_preferred_roles(value):
    """``Person.preferred_roles``: a list of ``{"rank": int, "role_name": str, "league": str|None}``
    wishes, as the slot manager sends them."""
    if not isinstance(value, list):
        raise ValidationError("Preferred roles must be a list.")
    for entry in value:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"rank", "role_name", "league"}
            or isinstance(entry["rank"], bool)
            or not isinstance(entry["rank"], int)
            or not isinstance(entry["role_name"], str)
            or not entry["role_name"].strip()
            or not (entry["league"] is None or isinstance(entry["league"], str))
        ):
            raise ValidationError(
                "Each preferred role needs an integer rank, a role_name and a league (or null)."
            )


class Person(models.Model):
    """A person at this tournament: a volunteer, or someone applying to be one.

    Holds personal data (gender, region, age, country, languages, the application note). Gender and age
    show on the People pages (organizers and the sport's committee), never on applications, whose
    list can only be filtered by age group; Volunteer applications shows languages and the note to the
    organizers and committee members who may decide the application, and the dashboard shows
    deciding volunteers a short excerpt of the note (docs/data-protection.md, 2026-11-21).
    ``notes`` and ``preferences`` are free text and must not collect anything more sensitive.
    """

    class Status(models.TextChoices):
        APPLIED = "applied", "Waiting"
        WAITLISTED = "waitlist", "Waiting list"
        APPROVED = "approved", "Accepted"
        DECLINED = "declined", "Not accepted"
        WITHDRAWN = "withdrawn", "Withdrawn"

    class TShirt(models.TextChoices):
        XS = "xs", "XS"
        S = "s", "S"
        M = "m", "M"
        L = "l", "L"
        XL = "xl", "XL"
        XXL = "xxl", "XXL"
        XXXL = "xxxl", "XXXL"

    class Diet(models.TextChoices):
        VEGETARIAN = "vegetarian", _("Vegetarian")
        VEGAN = "vegan", _("Vegan")
        NO_PORK = "no_pork", _("No pork")
        HALAL = "halal", _("Halal")
        KOSHER = "kosher", _("Kosher")
        GLUTEN_FREE = "gluten_free", _("Gluten-free")
        LACTOSE_FREE = "lactose_free", _("Lactose-free")
        NUT_ALLERGY = "nut_allergy", _("Nut allergy")

    class Gender(models.TextChoices):
        MALE = "male", pgettext_lazy("gender", "Male")
        FEMALE = "female", pgettext_lazy("gender", "Female")
        UNISEX = "unisex", pgettext_lazy("gender", "Other")

    English = EnglishLevel

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="people"
    )
    external_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "This person's id in the system the CSV comes from. Re-imports match on it "
            "first, so a corrected export updates people instead of duplicating them."
        ),
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(
        blank=True,
        default="",
        help_text="Contact address; the fallback a re-import matches on when there is no id.",
    )
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True, default="")
    age = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(10), MaxValueValidator(120)]
    )
    #: The RCJ region they belong to.
    region = models.CharField(
        max_length=50, choices=region_choices, blank=True, default="", db_default=""
    )
    country = CountryField(blank=True)
    english_proficiency = models.CharField(
        max_length=12, choices=English.choices, blank=True, default=""
    )
    past_tournaments = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="The RoboCup tournaments they have been to (core.people.past_tournaments).",
    )
    notes = models.TextField(
        blank=True,
        default="",
        max_length=1000,
        validators=[MaxLengthValidator(1000)],
        help_text=(
            "Operational notes only. Do NOT store passport numbers, "
            "emergency contacts, or other sensitive personal data."
        ),
    )
    preferences = models.TextField(
        blank=True,
        default="",
        max_length=1000,
        validators=[MaxLengthValidator(1000)],
        help_text="What they would like to do, in their words (e.g. 'Maze judge, else referee').",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="person_records",
        help_text="Sign-in account, so the person can be granted permissions to this tournament.",
    )
    league_type = models.CharField(
        max_length=16,
        choices=league_type_choices,
        blank=True,
        default="",
        help_text="The sport they help with; the volunteer list sorts and filters by it.",
    )
    disciplines = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "Every sport they help with, comma separated (first = ``league_type``). Empty means "
            "just ``league_type``; read it through ``discipline_list``."
        ),
    )
    preferred_roles = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_preferred_roles],
        help_text=(
            "Ranked wishes as the slot manager sends them: "
            '[{"rank": 1, "role_name": "...", "league": "..." or null}].'
        ),
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.APPROVED)
    referee_answers = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "What they answered on the referee card of the application: organizations, "
            "regions, leagues they can and want to referee, team conflicts and other "
            "conflicts. A new referee record is filled from it; for an existing one the "
            "committee sees what changed."
        ),
    )
    referee_answers_decided = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "The referee answers as they were when the Soccer committee or an organizer last "
            "decided on this person (or made the referee record from them). What differs from "
            "this copy is shown as an update on their page."
        ),
    )
    application_decided = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "The wishes and the volunteer's note as a decider last saw them. What differs from "
            "this copy marks the person as updated."
        ),
    )
    tshirt_size = models.CharField(max_length=4, choices=TShirt.choices, blank=True, default="")
    #: Codes, and names typed before there was a list (``core.people.spoken``).
    languages = models.CharField(max_length=200, blank=True, default="")
    # The database trigger core_archive_diet (migration 0010) clears dietary and dietary_note when
    # a tournament is archived; renaming either column means updating the trigger.
    # db_default on the NOT NULL columns 0010 adds: the previous release leaves them out of its
    # INSERT while a deploy or a rollback runs.
    dietary = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="Dietary requirements (Diet values), asked while the tournament asks for them.",
    )
    dietary_note = models.CharField(
        "Own dietary entries",
        max_length=200,
        blank=True,
        default="",
        db_default="",
        help_text="What they added to the list, separated by commas.",
    )
    # Health details: seen like the dietary answers, but never handed to the caterer.
    other_limitations = models.TextField(
        blank=True,
        default="",
        db_default="",
        max_length=500,
        validators=[MaxLengthValidator(500)],
        help_text="Limitations besides food (mobility, hearing, vision), asked with the diet.",
    )
    # db_default: code that doesn't know these columns (the previous release) can still add
    # people (docs/deploy.md).
    symposium_attending = models.BooleanField(
        default=False,
        db_default=False,
        help_text="They said they will attend the RoboCup Symposium (international tournaments).",
    )
    # The database trigger core_archive_application (migration 0023) clears these nine and
    # other_limitations when a tournament is archived, like the dietary answers.
    availability_note = models.TextField(
        blank=True,
        default="",
        db_default="",
        max_length=500,
        validators=[MaxLengthValidator(500)],
        help_text="What they wrote about their days, on the volunteer form.",
    )
    travelling_with_team = models.BooleanField(default=False, db_default=False)
    team_name = models.CharField(
        max_length=100,
        blank=True,
        default="",
        db_default="",
        help_text="The competing team they travel with, as they typed it.",
    )
    visa_letter = models.BooleanField(
        default=False,
        db_default=False,
        help_text="They need a visa invitation letter (international tournaments).",
    )
    staying_with_team = models.BooleanField(
        null=True,
        blank=True,
        help_text="Whether they stay in the same place as that team; empty: not answered.",
    )
    arrival_at = models.DateTimeField(null=True, blank=True)
    departure_at = models.DateTimeField(null=True, blank=True)
    # "I don't know yet" is an answer of its own: someone never asked has neither it nor a time.
    arrival_unknown = models.BooleanField(
        default=False,
        db_default=False,
        help_text="They said they do not know yet when they arrive.",
    )
    departure_unknown = models.BooleanField(
        default=False,
        db_default=False,
        help_text="They said they do not know yet when they leave.",
    )
    application_note = models.TextField(
        blank=True, default="", max_length=1000, validators=[MaxLengthValidator(1000)]
    )
    join_link = models.ForeignKey(
        "core.JoinLink",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="people",
        help_text="The join link they applied through, if any.",
    )
    accommodation_block = models.ForeignKey(
        "core.AccommodationBlock",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="people",
        help_text="The block picked for their bed when they were accepted; empty: their roles' "
        "block.",
    )
    #: Their group (``core.people.groups``): a league, or General Volunteers; neither: none yet.
    group_league = models.ForeignKey(
        "core.League", on_delete=models.SET_NULL, null=True, blank=True, related_name="volunteers"
    )
    general_volunteer = models.BooleanField(default=False, db_default=False)
    #: Where they said they would like to help: the ids of leagues, and "general" for General
    #: Volunteers, as strings (``core.people.groups``); empty: not asked. The roles they wish for
    #: (``preferred_roles``) are a second, optional answer.
    preferred_groups = models.JSONField(default=list, db_default=[], blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    retraction_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When the volunteer asked the organizers to retract their application; empty when "
            "no request is pending (core.people.retract)."
        ),
    )
    retraction_reason = models.TextField(
        blank=True, default="", max_length=1000, validators=[MaxLengthValidator(1000)]
    )
    privacy_notice = models.ForeignKey(
        "core.PrivacyNotice",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="+",
        help_text=(
            "The privacy notice text they confirmed last (core.people.consent); empty: they "
            "were not asked, or confirmed none."
        ),
    )
    #: Which translation of the notice they read; empty: its main text.
    privacy_notice_language = models.CharField(max_length=10, blank=True, default="", db_default="")
    privacy_notice_at = models.DateTimeField(null=True, blank=True)
    retain_data_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Since when they agree that their data and volunteering record are retained for a "
            "later sign-up; empty: they do not, and archiving the tournament blanks their "
            "personal details (core.people.retention)."
        ),
    )
    other_events_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Since when they want to hear of other RoboCup and related volunteering; empty: they "
            "do not."
        ),
    )
    answered_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When they last changed their answers here: confirmed the notice, or ticked or "
            "withdrew a box. A new application elsewhere starts from the answers changed last."
        ),
    )
    note_changed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When an approved person last changed their note to the organizers; the volunteer "
            "to-do counts from it until the note is read."
        ),
    )
    referee_answers_changed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When an approved person last changed their referee answers; the volunteer to-do "
            "counts from it while the answers have an open row."
        ),
    )
    wishes_changed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When an approved person last changed their wishes, referee answers or join link; "
            "cleared once someone saves their page (Ruling G)."
        ),
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    application_changed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the volunteer last sent their application again with something changed.",
    )
    application_changed_parts = models.JSONField(
        default=list,
        blank=True,
        db_default=models.Value([], models.JSONField()),
        help_text=(
            "The parts that change touched (core.people.updates.PARTS), without their values."
        ),
    )
    # db_default on the NOT NULL columns 0007 adds: the previous release leaves them out of its
    # INSERT while a revert is deployed (docs/deploy.md).
    applied_late = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Applied after the tournament's application close date.",
    )
    # What an open application waits for beside a decision; each is cleared by the next step.
    handed_back_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When a league committee or the LOC handed the application back to the organizers.",
    )
    info_asked_at = models.DateTimeField(
        null=True, blank=True, help_text="When the volunteer was asked for more information."
    )
    chosen_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="International tournaments: when someone accepted the application. The "
        "volunteer is told once the acceptance email is sent.",
    )
    motivation = models.TextField(
        "Why do you wish to be a volunteer for RoboCup?",
        blank=True,
        default="",
        db_default="",
        max_length=2000,
        validators=[MaxLengthValidator(2000)],
    )
    about = models.TextField(
        "About you",
        blank=True,
        default="",
        db_default="",
        max_length=2000,
        validators=[MaxLengthValidator(2000)],
        help_text="The statement from their profile when they applied.",
    )
    accommodation_support = models.BooleanField(
        default=False,
        db_default=False,
        help_text="They ticked that they would like accommodation support.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["last_name", "first_name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(league_type__in=["", "soccer", "rescue", "onstage"]),
                name="core_person_league_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(group_league=None) | models.Q(general_volunteer=False),
                name="core_person_one_group",
            ),
            models.UniqueConstraint(
                fields=["tournament", "user"],
                condition=models.Q(user__isnull=False),
                name="core_person_one_account_per_tournament",
                violation_error_message=(
                    "That sign-in account is already linked to another person here."
                ),
            ),
            models.UniqueConstraint(
                models.F("tournament"),
                Lower("email"),
                condition=~models.Q(email=""),
                name="core_person_email_per_tournament",
                violation_error_message=(
                    "Another person in this tournament already uses that email address."
                ),
            ),
            models.UniqueConstraint(
                models.F("tournament"),
                Lower("external_id"),
                condition=~models.Q(external_id=""),
                name="core_person_external_id_per_tournament",
                violation_error_message=("Another person in this tournament already has that id."),
            ),
        ]

    def __str__(self):
        return f"{self.last_name}, {self.first_name}"

    @property
    def discipline_list(self) -> list[str]:
        """The sports they help with; ``league_type`` alone when ``disciplines`` is empty."""
        listed = [d for d in self.disciplines.split(",") if d]
        return listed or ([self.league_type] if self.league_type else [])

    def set_disciplines(self, keys) -> None:
        """Set the list (the first is the primary ``league_type``); the caller saves
        ``league_type`` and ``disciplines``."""
        keys = list(dict.fromkeys(k for k in keys if k))
        self.league_type = keys[0] if keys else ""
        self.disciplines = ",".join(keys) if len(keys) > 1 else ""

    def get_region_display(self) -> str:
        """The home region as staff read it; Global stands for a country in none of the regions."""
        if self.region == GLOBAL:
            return NOT_LISTED
        return REGIONS[self.region].name if self.region in REGIONS else self.region

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    @property
    def language_names(self) -> str:
        """The languages they speak, by name."""
        return language_names(self.languages)

    @property
    def tournaments_worked(self) -> int:
        """How many past tournaments they helped at, by their own answer."""
        return past.worked_at(self.past_tournaments)

    @property
    def past_tournament_lines(self) -> list[str]:
        return past.lines(self.past_tournaments)

    def clean(self):
        super().clean()
        # Normalised here so the partial unique index can't be bypassed by case.
        self.email = (self.email or "").strip().lower()

    @cached_property
    def leagues_by_name(self) -> dict:
        """The tournament's leagues by case-folded name (``share_leagues`` fills it for a list)."""
        return {league.name.casefold(): league for league in self.tournament.leagues.all()}

    @property
    def chosen_leagues(self) -> list:
        """The leagues they would like to help with, from the shared lookup."""
        if not self.preferred_groups:
            return []
        return [lg for lg in self.leagues_by_name.values() if str(lg.pk) in self.preferred_groups]

    @property
    def wishes_general_only(self) -> bool:
        """With no :meth:`wished_sports`: no league committee decides (Ruling AM)."""
        return bool(self.preferred_roles or self.preferred_groups)

    def wish_leagues(self, role_name: str | None = None, *, wishes=None) -> list:
        """The tournament's leagues their wishes name, best ranked first (only the wishes for
        ``role_name`` if given). A league name that no longer exists is skipped. ``wishes``
        reads that list instead of their current wishes (the copy taken when they were accepted,
        ``application_decided["wishes"]``)."""
        if wishes is None:
            wishes = self.preferred_roles
        wishes = sorted(wishes or [], key=lambda wish: wish["rank"])
        names = [
            wish["league"].strip().casefold()
            for wish in wishes
            if wish["league"] and (role_name is None or wish["role_name"] == role_name)
        ]
        if not names:
            return []
        found = (self.leagues_by_name.get(name) for name in names)
        return list(dict.fromkeys(league for league in found if league is not None))

    @cached_property
    def role_sports(self) -> dict:
        """``{role name (case-folded): sport}`` of the tournament's roles of no league that
        belong to a sport (``share_leagues`` fills it for a list)."""
        return _role_sports(self.tournament)

    def role_wish_sport(self, wish) -> str:
        """The sport of a wish for a role of no league (a Referee wish: soccer); "" for none."""
        if wish["role_name"] == REFEREE_WISH:
            return Sport.SOCCER.value
        return self.role_sports.get(wish["role_name"].casefold()) or ""

    def wished_sports(self, *, wishes=None) -> set[str]:
        """The sports their application is for: those of the leagues they prefer (not with
        ``wishes``, an earlier copy), those of the leagues their wishes name, of the
        roles of no league their wishes name (a Referee wish: soccer) and of their join link's
        disciplines. Empty when it names none: then any sport's committee decides it if it has
        no wishes, the organizers alone if it wishes only for roles of no sport (Ruling AM).
        ``wishes`` as in :meth:`wish_leagues`."""
        chosen = self.chosen_leagues if wishes is None else []
        if wishes is None:
            wishes = self.preferred_roles
        sports = {league.league_type for league in self.wish_leagues(wishes=wishes)}
        sports.update(league.league_type for league in chosen)
        for wish in wishes or []:
            if wish["league"]:
                continue
            if sport := self.role_wish_sport(wish):
                sports.add(sport)
        if self.join_link_id:
            sports.update(self.join_link.join_disciplines)
        return sports

    @property
    def offers_to_referee(self) -> bool:
        """They offered to referee (a Referee wish, with a league or none): approving their
        application also makes them a referee."""
        return any(wish["role_name"] == REFEREE_WISH for wish in self.preferred_roles or [])

    def set_referee_wishes(self, leagues, *, offer: bool = True) -> None:
        """Make their league picks ``leagues``, ranked in that order after their other wishes:
        Referee wishes when they ``offer`` to referee (one without a league when they name
        none), else Volunteer wishes. The caller saves."""
        others = [
            wish
            for wish in sorted(self.preferred_roles or [], key=lambda wish: wish["rank"])
            if wish["role_name"] not in _LEAGUE_PICKS
        ]
        role_name = REFEREE_WISH if offer else VOLUNTEER_WISH
        picks = [
            {"role_name": role_name, "league": league.name} for league in dict.fromkeys(leagues)
        ]
        if offer and not picks:
            picks = [{"role_name": REFEREE_WISH, "league": None}]
        self.preferred_roles = [
            {**wish, "rank": rank} for rank, wish in enumerate([*others, *picks], start=1)
        ]

    def add_referee_wishes(self, leagues, *, offer: bool = True) -> None:
        """Add league picks for the ``leagues`` not picked yet, ranked after every wish they
        have: Referee wishes when they ``offer`` to referee (one without a league if they have
        no Referee wish and name none), else Volunteer wishes (a league they would referee
        already counts as picked). The caller saves."""
        role_name = REFEREE_WISH if offer else VOLUNTEER_WISH
        counted = (REFEREE_WISH,) if offer else _LEAGUE_PICKS
        wishes = list(self.preferred_roles or [])
        wished = {
            wish["league"].strip().casefold()
            for wish in wishes
            if wish["role_name"] in counted and wish["league"]
        }
        rank = max((wish["rank"] for wish in wishes), default=0)
        for league in dict.fromkeys(leagues):
            if league.name.strip().casefold() not in wished:
                rank += 1
                wishes.append({"rank": rank, "role_name": role_name, "league": league.name})
        if offer and not any(wish["role_name"] == REFEREE_WISH for wish in wishes):
            wishes.append({"rank": rank + 1, "role_name": REFEREE_WISH, "league": None})
        self.preferred_roles = wishes

    def add_wishes(self, picks) -> None:
        """Add the ``picks`` (``{"role_name", "league"}``, best first) they do not wish for yet,
        ranked after every wish they have. The caller saves."""
        wishes = list(self.preferred_roles or [])

        def key(wish):
            return (wish["role_name"].strip().casefold(), (wish["league"] or "").casefold())

        wished = {key(wish) for wish in wishes}
        rank = max((wish["rank"] for wish in wishes), default=0)
        for pick in picks:
            # A Referee pick without a league adds nothing when they already offer to referee
            # (as add_referee_wishes): a re-send would else grow a league-less wish.
            if (
                pick["role_name"] == REFEREE_WISH
                and not pick["league"]
                and any(wish["role_name"] == REFEREE_WISH for wish in wishes)
            ):
                continue
            if key(pick) not in wished:
                wished.add(key(pick))
                rank += 1
                wishes.append({**pick, "rank": rank})
        self.preferred_roles = wishes


def _role_sports(tournament) -> dict:
    return {
        name.casefold(): sport
        for name, sport in tournament.roles.filter(league=None)
        .exclude(sport="")
        .values_list("name", "sport")
    }


def share_leagues(people, tournament) -> list:
    """``people`` as a list sharing one lookup of ``tournament``'s leagues for ``wish_leagues``
    and one of its roles' sports for ``wished_sports``."""
    people = list(people)
    by_name = {league.name.casefold(): league for league in tournament.leagues.all()}
    role_sports = _role_sports(tournament) if people else {}
    for person in people:
        person.leagues_by_name = by_name
        person.role_sports = role_sports
    return people


class RoleAssignment(models.Model):
    """A role a person was given. A role with a ``permission`` makes it what an approved
    person may change here; deleting it also drops the reviewer rows that permission made
    (``documents.models``)."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="assignments")
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="assignments")
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["role", "id"]
        constraints = [
            models.UniqueConstraint(fields=["person", "role"], name="core_roleassignment_uniq")
        ]

    def __str__(self):
        return f"{self.person} -> {self.role}"

    def clean(self):
        super().clean()
        if self.person_id is None or self.role_id is None:
            return
        if self.role.tournament_id != self.person.tournament_id:
            raise ValidationError({"role": "Role must belong to the person's tournament."})


class PersonAvailability(models.Model):
    """A window in which a person can help (aware datetimes; it must overlap the tournament's
    dates, partial overlap is fine). One list for every volunteer: the application fills it,
    referee planning and the referee calendar read it (``core.people.availability``)."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="availability")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["person", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="core_personavailability_ends_after_start",
            )
        ]

    def __str__(self):
        # The person alone: the activity log names a row by this, and when someone can help
        # is masked there (#692).
        return str(self.person)

    def clean(self):
        super().clean()
        if self.person_id is None or self.starts_at is None or self.ends_at is None:
            return
        from core.people.availability import check_window_in_tournament

        naive = {
            f: f"{f} must be a timezone-aware datetime."
            for f in ("starts_at", "ends_at")
            if timezone.is_naive(getattr(self, f))
        }
        if naive:
            raise ValidationError(naive)
        check_window_in_tournament(self.person.tournament, self.starts_at, self.ends_at)


class ApplicationMarker(models.Model):
    """What stays of an application the organizers deleted because the volunteer retracted it
    or did not show up (``core.people.retract.delete_application``): the name, the e-mail
    (lowercased), the kind, the reason and when. Organizers of the same tournament see it on a
    later application with the same e-mail. Kept until deleted by hand (#601)."""

    class Kind(models.TextChoices):
        RETRACTED = "retracted", "Retracted"
        NO_SHOW = "no_show", "Did not show up"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="application_markers"
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(blank=True, default="")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.RETRACTED)
    reason = models.TextField(
        blank=True, default="", max_length=1000, validators=[MaxLengthValidator(1000)]
    )
    created_at = models.DateTimeField(auto_now_add=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.last_name}, {self.first_name} ({self.get_kind_display()})"

    @property
    def verb(self) -> str:
        """What the page says before the date: "Retracted an application" or "Did not show up"."""
        if self.kind == self.Kind.NO_SHOW:
            return "Did not show up"
        return "Retracted an application"


def in_discipline(queryset, sport: str):
    """People who help with ``sport`` (their primary ``league_type`` or any listed one)."""
    return queryset.filter(models.Q(league_type=sport) | models.Q(disciplines__contains=sport))
