from dataclasses import dataclass
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from auditlog.registry import auditlog
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.functions import Lower, Upper
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils.timezone import now
from django_countries.fields import CountryField


def validate_timezone(value):
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError, KeyError, ValueError:
        raise ValidationError(f"'{value}' is not a valid IANA timezone.") from None


class UserManager(BaseUserManager):
    @classmethod
    def normalize_email(cls, email):
        # Lowercase the whole address, not just the domain as Django does.
        return super().normalize_email(email).lower()

    def _create_user_object(self, email, password, **extra_fields):
        if not email:
            raise ValueError("email is required")
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.password = make_password(password)
        return user

    def _create_user(self, email, password, **extra_fields):
        user = self._create_user_object(email, password, **extra_fields)
        user.save(using=self._db)
        return user

    async def _acreate_user(self, email, password, **extra_fields):
        user = self._create_user_object(email, password, **extra_fields)
        await user.asave(using=self._db)
        return user

    @staticmethod
    def _with_flags(extra_fields, *, superuser):
        extra_fields.setdefault("is_staff", superuser)
        extra_fields.setdefault("is_superuser", superuser)
        if superuser:
            for flag in ("is_staff", "is_superuser"):
                if extra_fields[flag] is not True:
                    raise ValueError(f"Superuser must have {flag}=True.")
        return extra_fields

    def create_user(self, email=None, password=None, **extra_fields):
        return self._create_user(email, password, **self._with_flags(extra_fields, superuser=False))

    async def acreate_user(self, email=None, password=None, **extra_fields):
        fields = self._with_flags(extra_fields, superuser=False)
        return await self._acreate_user(email, password, **fields)

    def create_superuser(self, email=None, password=None, **extra_fields):
        return self._create_user(email, password, **self._with_flags(extra_fields, superuser=True))

    async def acreate_superuser(self, email=None, password=None, **extra_fields):
        fields = self._with_flags(extra_fields, superuser=True)
        return await self._acreate_user(email, password, **fields)

    def get_by_natural_key(self, email):
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": email})

    async def aget_by_natural_key(self, email):
        return await self.aget(**{f"{self.model.USERNAME_FIELD}__iexact": email})


class User(AbstractUser):
    email = models.EmailField(unique=True, blank=False)
    username = models.CharField(max_length=150, blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = UserManager()

    class Meta(AbstractUser.Meta):
        constraints = [models.UniqueConstraint(Lower("email"), name="core_user_email_ci_uniq")]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = UserManager.normalize_email(self.email)
        # The admin JSONField form turns a cleared textarea into None on a NOT NULL column.
        if self.external_ref is None:
            self.external_ref = {}
        super().save(*args, **kwargs)


class Region(models.Model):
    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=200, unique=True)
    country_codes = CountryField(multiple=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class RegionAdmin(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="region_admin_roles")
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name="admins")
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "region"], name="core_regionadmin_user_region_uniq"
            )
        ]

    def __str__(self):
        return f"{self.user} — {self.region}"


class Tournament(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name="tournaments")
    start_date = models.DateField()
    end_date = models.DateField()
    timezone = models.CharField(
        max_length=63,
        validators=[validate_timezone],
        help_text="IANA timezone name, e.g. Europe/London",
    )
    is_public = models.BooleanField(default=False)
    description = models.TextField(blank=True, default="")
    # Legacy: League.scoring() no longer falls back to these. Only the CatiGoal
    # import still uses them -- it writes them when it creates a tournament and
    # the refresh reads them back as the default when the tournament has no
    # Soccer league yet. Do not add new readers; a follow-up will move that
    # default onto the import settings and drop the columns.
    points_win = models.PositiveSmallIntegerField(default=3)
    points_draw = models.PositiveSmallIntegerField(default=1)
    points_loss = models.PositiveSmallIntegerField(default=0)
    has_third_place_match = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="core_tournament_end_date_gte_start_date",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(is_archived=True, archived_at__isnull=False)
                    | models.Q(is_archived=False, archived_at__isnull=True)
                ),
                name="core_tournament_archived_state_consistent",
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self._sync_archived_at()
        # archived_at must travel with is_archived or the CheckConstraint fires.
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "is_archived" in update_fields:
            kwargs["update_fields"] = list({*update_fields, "archived_at"})
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "End date cannot be before start date."})
        self._sync_archived_at()

    def _sync_archived_at(self):
        if self.is_archived and not self.archived_at:
            self.archived_at = now()
        elif not self.is_archived and self.archived_at:
            self.archived_at = None


class TournamentMembership(models.Model):
    """A tournament host. Every narrower right is a ``StaffGrant`` role."""

    class Role(models.TextChoices):
        HOST = "host", "Host"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tournament_memberships")
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=10, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament"], name="core_tournamentmembership_user_tournament_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(role="host"),
                name="core_tournamentmembership_role_valid",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.tournament} ({self.get_role_display()})"


class StaffGrant(models.Model):
    """One hardcoded staff role (``core.roles.ROLES``) for one sport, sub-league or league.

    ``league`` and ``subleague`` empty mean "every league of the role's sport";
    ``subleague`` (rescue only) means every league of that sub-league, e.g. all
    Simulation leagues. Both cover leagues created later. Hosts grant any role;
    committee members grant the non-committee roles of their own sport within their
    own scope (``core.scopes.grantable_scopes``).
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_grants")
    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="staff_grants"
    )
    role = models.CharField(max_length=40)
    league = models.ForeignKey(
        "League",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="staff_grants",
        help_text="Empty: every league of the role's sport (or of ``subleague``).",
    )
    subleague = models.CharField(
        max_length=16,
        blank=True,
        help_text="Rescue sub-league group (core.roles.RESCUE_GROUPS); only without a league.",
    )
    granted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament", "role", "league"],
                name="core_staffgrant_league_uniq",
                condition=models.Q(league__isnull=False),
            ),
            models.UniqueConstraint(
                fields=["user", "tournament", "role", "subleague"],
                name="core_staffgrant_sport_uniq",
                condition=models.Q(league__isnull=True),
            ),
            models.CheckConstraint(
                condition=models.Q(league__isnull=True) | models.Q(subleague=""),
                name="core_staffgrant_league_or_subleague",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.role} ({self.scope_label})"

    @property
    def role_def(self):
        from core.roles import ROLES

        return ROLES[self.role]

    @property
    def scope_label(self) -> str:
        from core.roles import RESCUE_GROUPS

        if self.league_id:
            return f"{self.league.abbrev} · {self.league.name}"
        if self.subleague:
            return f"Rescue {RESCUE_GROUPS[self.subleague]}"
        return f"All {self.role_def.sport.value.title()}"

    def clean(self):
        from core.roles import RESCUE_GROUPS, ROLES, Sport

        if self.role not in ROLES:
            raise ValidationError({"role": "Unknown role."})
        role = ROLES[self.role]
        if (self.subleague or self.league_id is not None) and role.whole_sport:
            raise ValidationError({"role": f"{role.label} is granted for the whole sport only."})
        if self.subleague and (self.subleague not in RESCUE_GROUPS or role.sport != Sport.RESCUE):
            raise ValidationError({"subleague": "Sub-leagues exist for rescue roles only."})
        if self.league_id is not None:
            if not role.league_grants:
                raise ValidationError({"league": f"{role.label} is not granted per league."})
            if self.league.tournament_id != self.tournament_id:
                raise ValidationError({"league": "League belongs to another tournament."})
            if self.league.league_type != role.sport:
                raise ValidationError({"league": "League is not in the role's sport."})


@dataclass(frozen=True)
class LeagueScoring:
    """Duck-types as a Tournament for scoring code."""

    points_win: int
    points_draw: int
    points_loss: int
    bye_home_goals: int


SOCCER_POINTS_WIN_DEFAULT = 3
SOCCER_POINTS_DRAW_DEFAULT = 1
SOCCER_POINTS_LOSS_DEFAULT = 0


class League(models.Model):
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="leagues")
    name = models.CharField(max_length=100)
    abbrev = models.CharField(
        max_length=10,
        validators=[RegexValidator(r"^[A-Z0-9]+$", "Use uppercase letters and digits only.")],
        help_text="Short code used in URLs and match codes, e.g. IR, VIS, E1SK.",
    )
    order = models.PositiveIntegerField()

    class Type(models.TextChoices):
        SOCCER = "soccer", "Soccer"
        RESCUE = "rescue", "Rescue"
        ONSTAGE = "onstage", "OnStage"

    league_type = models.CharField(
        max_length=16,
        choices=Type.choices,
        default=Type.SOCCER,
        help_text="Competition family this league belongs to.",
    )

    # Soccer-only scoring; Rescue/OnStage leagues keep these NULL.
    points_win = models.PositiveSmallIntegerField(null=True, blank=True)
    points_draw = models.PositiveSmallIntegerField(null=True, blank=True)
    points_loss = models.PositiveSmallIntegerField(null=True, blank=True)
    bye_home_goals = models.PositiveSmallIntegerField(
        default=10, help_text="Goals credited to the present team in a bye win (away gets 0)."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            models.UniqueConstraint(
                "tournament", Upper("abbrev"), name="core_league_tournament_abbrev_ci_uniq"
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_league_tournament_name_uniq"
            ),
            models.UniqueConstraint(
                fields=["tournament", "order"], name="core_league_tournament_order_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(league_type__in=["soccer", "rescue", "onstage"]),
                name="core_league_type_valid",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.tournament})"

    def save(self, *args, **kwargs):
        if self.abbrev:
            self.abbrev = self.abbrev.upper()
        super().save(*args, **kwargs)

    def scoring(self) -> LeagueScoring:
        """Soccer scoring; the defaults only cover direct-ORM rows that bypassed the forms."""
        if self.league_type != self.Type.SOCCER:
            raise ValueError(
                f"League {self.pk} is {self.league_type!r}; soccer scoring is unavailable."
            )
        return LeagueScoring(
            points_win=(
                self.points_win if self.points_win is not None else SOCCER_POINTS_WIN_DEFAULT
            ),
            points_draw=(
                self.points_draw if self.points_draw is not None else SOCCER_POINTS_DRAW_DEFAULT
            ),
            points_loss=(
                self.points_loss if self.points_loss is not None else SOCCER_POINTS_LOSS_DEFAULT
            ),
            bye_home_goals=self.bye_home_goals,
        )


class Stage(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        OPEN = "open", "Open"
        COMPLETE = "complete", "Complete"

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="stages")
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField()
    league_app = models.CharField(
        max_length=32, help_text="Which per-league app owns this stage's config (e.g. 'soccer')."
    )
    stage_type = models.CharField(
        max_length=32,
        help_text="Interpreted by league_app. Soccer: round_robin | swiss | single_elim.",
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "order"], name="core_stage_league_order_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "open", "complete"]),
                name="core_stage_status_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["league_app", "stage_type"], name="core_stage_app_type_idx")
        ]

    def __str__(self):
        return f"{self.name} ({self.league.name})"


class Team(models.Model):
    """Mentor/members fields are PII about minors; never expose them publicly."""

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=120)
    country = CountryField()
    seed = models.PositiveIntegerField(null=True, blank=True)
    start_number = models.PositiveIntegerField(null=True, blank=True)
    mentor_name = models.CharField(max_length=200, blank=True, default="")
    mentor_email = models.EmailField(blank=True, default="")
    members = models.TextField(blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)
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


def _names_outside(rows, tournament_id) -> str:
    """Sorted, comma-joined names of queryset ``rows`` outside ``tournament_id``."""
    outside = rows.exclude(tournament_id=tournament_id).order_by("name")
    return ", ".join(outside.values_list("name", flat=True))


def _leagues_error(leagues, tournament_id, verb) -> str:
    """Error text for ``leagues`` outside the field's tournament ("" when all fit)."""
    names = _names_outside(leagues, tournament_id)
    return names and (
        f"All {verb} leagues must belong to the field's tournament. Wrong tournament: {names}."
    )


class Field(models.Model):
    """A pitch. Empty ``leagues`` means the field may host any league."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="fields")
    name = models.CharField(
        max_length=120,
        validators=[RegexValidator(r"\d", "Field name must contain a number.")],
        help_text="Must contain a number, e.g. 'Field 1'.",
    )
    short_name = models.CharField(
        max_length=20,
        validators=[RegexValidator(r"\d", "Field short name must contain a number.")],
        help_text="Must contain a number, e.g. 'F1'.",
    )
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="fields",
        help_text="Leagues this field may host. Empty means any league.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_field_tournament_name_uniq"
            )
        ]

    def __str__(self):
        return self.name

    def clean(self):
        # Catches links written past the m2m_changed guard (raw SQL, old data).
        super().clean()
        if self.tournament_id is None or self.pk is None:
            return
        error = _leagues_error(self.leagues.all(), self.tournament_id, "linked")
        if error:
            raise ValidationError({"leagues": error})


class StageEntry(models.Model):
    """Frozen stage participation: the source of truth for standings and fixtures."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        WITHDRAWN = "withdrawn", "Withdrawn"
        ADVANCED = "advanced", "Advanced"
        ELIMINATED = "eliminated", "Eliminated"

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="entries")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="stage_entries")
    group = models.PositiveIntegerField(null=True, blank=True)
    seed = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    entered_at = models.DateTimeField(auto_now_add=True)
    frozen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["stage", "group", "seed", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"], name="core_stageentry_stage_team_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "withdrawn", "advanced", "eliminated"]),
                name="core_stageentry_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(frozen_at__isnull=True)
                    | models.Q(frozen_at__gte=models.F("entered_at"))
                ),
                name="core_stageentry_frozen_gte_entered",
            ),
        ]
        indexes = [models.Index(fields=["stage", "group"], name="core_stageentry_group_idx")]

    def __str__(self):
        return f"{self.team} @ {self.stage} ({self.get_status_display()})"

    def clean(self):
        super().clean()
        # Descriptors (not ``_id``) so the check also fires for unsaved related objects.
        try:
            stage, team = self.stage, self.team
        except Stage.DoesNotExist, Team.DoesNotExist:
            return
        if stage is not None and team is not None and stage.league_id != team.league_id:
            raise ValidationError({"team": "Team's league must match the stage's league."})


@receiver(m2m_changed, sender=Field.leagues.through)
def _validate_field_leagues_invariant(sender, instance, action, pk_set, reverse, **kwargs):
    if action != "pre_add" or not pk_set:
        return
    if reverse:
        candidates = Field.objects.filter(pk__in=pk_set)
    elif instance.tournament_id is None:
        return
    else:
        candidates = League.objects.filter(pk__in=pk_set)
    names = _names_outside(candidates, instance.tournament_id)
    if names:
        raise ValueError(f"Cannot link Field to leagues from a different tournament: {names}")


class StageRound(models.Model):
    """One round of a Swiss stage; created by the fixture generator only."""

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="stage_rounds")
    index = models.PositiveIntegerField(help_text="1-based round index within the stage.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["stage", "index"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "index"], name="core_stageround_stage_index_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(index__gte=1), name="core_stageround_index_positive"
            ),
        ]

    def __str__(self):
        return f"{self.stage} round {self.index}"


class PendingToast(models.Model):
    """Cross-user flash message, drained on the recipient's next request."""

    class Level(models.TextChoices):
        INFO = "info", "Info"
        SUCCESS = "success", "Success"
        WARNING = "warning", "Warning"
        ERROR = "error", "Error"

    recipient = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="pending_toasts"
    )
    level = models.CharField(max_length=16, choices=Level.choices)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["recipient", "delivered_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(level__in=["info", "success", "warning", "error"]),
                name="core_pendingtoast_level_in_choices",
            )
        ]

    def __str__(self):
        return (
            f"PendingToast({self.recipient.email}, {self.level}, "
            f"created={self.created_at:%Y-%m-%d %H:%M})"
        )


for _model in (Tournament, League, Stage, Team, StageEntry, StageRound, StaffGrant):
    auditlog.register(_model)

# Bare imports so migration autodetection sees models living in feature modules.
from core.mail_models import MailTemplate, OutboundEmail  # noqa: E402, F401
from core.shorturl import ShortLink  # noqa: E402, F401
