"""Teams, their contacts and the tournament's contact kinds."""

import re

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.affiliation import home_region, validate_organizations, validate_regions
from core.models.league import League
from core.models.tournament import Tournament


class Team(models.Model):
    """Mentor/members fields are PII about minors; never expose them publicly."""

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=120)
    seed = models.PositiveIntegerField(null=True, blank=True)
    start_number = models.PositiveIntegerField(null=True, blank=True)
    mentor_name = models.CharField(max_length=200, blank=True, default="")
    mentor_email = models.EmailField(blank=True, default="")
    members = models.TextField(blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)
    organizations = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_organizations],
        verbose_name=_("Organizations / schools"),
        help_text=_(
            "Schools or clubs the team belongs to (several allowed). Staff only, never shown "
            "publicly."
        ),
    )
    regions = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_regions],
        help_text=_(
            "The team's RCJ regions, home region first (several allowed). Staff only, never "
            "shown publicly."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["league", "name"], name="core_team_league_name_uniq"),
            models.UniqueConstraint(
                fields=["league", "start_number"],
                condition=models.Q(start_number__isnull=False),
                name="core_team_league_start_number_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def home_region(self) -> str:
        """The first listed region, used for grouping and counting ("" when none)."""
        return home_region(self.regions)


_DISCORD_RE = re.compile(r"^(?:[a-z0-9_.]{2,32}|[a-z0-9_.]{2,32}#\d{4})$")
_PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def normalize_discord(value: str, *, strict: bool = False) -> str:
    """Strip, drop a leading ``@``, lowercase; ``strict`` also validates (ValidationError)."""
    value = (value or "").strip().removeprefix("@").lower()
    if strict and value and not _DISCORD_RE.fullmatch(value):
        raise ValidationError(
            gettext("Enter a Discord username: 2 to 32 letters, digits, underscores or dots.")
        )
    return value


def normalize_phone(value: str, *, strict: bool = False) -> str:
    """Drop spaces, dashes, dots and brackets; a leading ``00`` becomes ``+``."""
    value = re.sub(r"[\s\-.()\[\]]", "", value or "")
    if value.startswith("00"):
        value = "+" + value[2:]
    if strict and value and not _PHONE_RE.fullmatch(value):
        raise ValidationError(
            gettext("Enter the number with its country code, e.g. +49 151 2345678.")
        )
    return value


class ContactKind(models.Model):
    """One kind of team contact of a tournament (TP-12 b): Member and Mentor to begin with, and
    any a host adds (Coach, Parent ...). ``TeamContact.kind`` holds the ``key``, the way a
    calendar item holds the keys of its categories; audiences and mails name a kind by it, so
    a rename changes only ``name``. Member and Mentor are built in: the sending code speaks of
    mentors, so they can be renamed but not deleted."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="contact_kinds"
    )
    key = models.SlugField(max_length=40)
    name = models.CharField(max_length=60)
    order = models.PositiveSmallIntegerField(default=0)
    built_in = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "key"], name="core_contactkind_tournament_key_uniq"
            ),
            models.UniqueConstraint(
                "tournament", Lower("name"), name="core_contactkind_tournament_name_ci_uniq"
            ),
        ]

    def __str__(self):
        return self.name


class TeamContact(models.Model):
    """Private roster addresses. Contacts grant team access, never staff rights."""

    class Kind(models.TextChoices):
        """The two kinds every tournament starts with (their keys); a host may add more
        (``ContactKind``), so this is no longer the list of valid kinds."""

        # Printed on badges and the names a tournament's kinds start with, so in English.
        MENTOR = "mentor", "Mentor"  # not translated
        MEMBER = "member", "Member"  # not translated

    class ConsentSource(models.TextChoices):
        REGISTRATION = "registration", "Registration"  # not translated: on no page
        CSV_IMPORT = "csv_import", "CSV import"  # not translated: on no page
        IN_PERSON = "in_person", "In person"  # not translated: on no page

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="contacts")
    email = models.EmailField()
    name = models.CharField(max_length=200, blank=True)
    #: The ``key`` of one of the tournament's ``ContactKind`` rows (checked in ``clean``).
    kind = models.CharField(max_length=40, default=Kind.MEMBER.value)
    # Staff-only messaging details (#384), stored only with the contact's consent. Masked
    # in the audit log; purged on archive unless ``keep_after_archive``.
    discord_handle = models.CharField(max_length=40, blank=True, default="")
    phone = models.CharField(
        _("Phone / WhatsApp"),
        max_length=20,
        blank=True,
        default="",
        help_text=_("With country code."),
    )
    consent_at = models.DateTimeField(null=True, blank=True)
    consent_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    consent_source = models.CharField(
        max_length=12, choices=ConsentSource.choices, blank=True, default=""
    )
    keep_after_archive = models.BooleanField(
        default=False,
        help_text=_("Keep the Discord handle and phone after the tournament is archived."),
    )

    class Meta:
        ordering = ["kind", "name", "email", "pk"]
        constraints = [
            models.UniqueConstraint("team", Lower("email"), name="core_teamcontact_email_ci_uniq"),
            models.CheckConstraint(
                condition=(
                    models.Q(discord_handle="", phone="") | models.Q(consent_at__isnull=False)
                ),
                name="core_teamcontact_messaging_needs_consent",
            ),
            models.CheckConstraint(
                condition=models.Q(keep_after_archive=False) | models.Q(consent_at__isnull=False),
                name="core_teamcontact_keep_needs_consent",
            ),
        ]

    def __str__(self):
        return self.name or self.email

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        self.discord_handle = normalize_discord(self.discord_handle)
        self.phone = normalize_phone(self.phone)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        self.email = self.email.strip().lower()
        errors = {}
        for name, normalize in (("discord_handle", normalize_discord), ("phone", normalize_phone)):
            try:
                setattr(self, name, normalize(getattr(self, name), strict=True))
            except ValidationError as exc:
                errors[name] = exc
        if errors:
            raise ValidationError(errors)
        if self.has_messaging and not self.consent_at:
            raise ValidationError(
                {"consent_at": gettext("Tick the consent box to store a Discord handle or phone.")}
            )
        if self.team_id and not self.kind_exists():
            raise ValidationError(
                {"kind": gettext("Choose one of the contact kinds of this tournament.")}
            )

    def kind_exists(self) -> bool:
        """Whether ``kind`` is a kind of the team's tournament (the two built-in ones always)."""
        if self.kind in (self.Kind.MEMBER.value, self.Kind.MENTOR.value):
            return True
        return ContactKind.objects.filter(
            tournament_id=self.team.league.tournament_id, key=self.kind
        ).exists()

    def get_kind_display(self) -> str:
        """The kind's name in the team's tournament (one query; lists pass names in instead)."""
        names = getattr(self, "_kind_names", None)
        if names is None:
            names = dict(
                ContactKind.objects.filter(
                    tournament_id=self.team.league.tournament_id
                ).values_list("key", "name")
            )
        if self.kind in names:
            return names[self.kind]
        if self.kind in self.Kind.values:
            return self.Kind(self.kind).label
        return self.kind.replace("_", " ").capitalize()

    @property
    def has_messaging(self) -> bool:
        return bool(self.discord_handle or self.phone)
