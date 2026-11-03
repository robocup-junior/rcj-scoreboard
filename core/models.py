import logging
from dataclasses import dataclass
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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

from core.affiliation import home_region, validate_organizations, validate_regions
from core.audit import audit_register, audit_register_site
from core.regions import region_choices
from core.roles import ROLES

logger = logging.getLogger(__name__)


def validate_timezone(value):
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError, KeyError, ValueError:
        raise ValidationError(f"'{value}' is not a valid IANA timezone.") from None


def tournament_tz(tournament) -> ZoneInfo:
    """The tournament's zone; a corrupt stored value falls back to UTC with a warning."""
    try:
        return ZoneInfo(tournament.timezone)
    except ZoneInfoNotFoundError, KeyError, ValueError:  # what validate_timezone rejects
        logger.warning(
            "Tournament %s has invalid timezone %r; falling back to UTC",
            tournament.slug,
            tournament.timezone,
        )
        return ZoneInfo("UTC")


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
    # Sport keys (League.Type values) in the order this user dragged the sidebar's sport
    # groups into; see core.sports.ordered_sports. Sports missing here keep their default slot.
    nav_sport_order = models.JSONField(default=list, blank=True)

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


class RegionAdmin(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="region_admin_roles")
    region = models.CharField(max_length=50, choices=region_choices)
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "region"], name="core_regionadmin_user_region_uniq"
            )
        ]

    def __str__(self):
        return f"{self.user} — {self.get_region_display()}"


class Tournament(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    region = models.CharField(max_length=50, choices=region_choices, db_index=True)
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
    # Roles NOT given by default to people added to the tournament (#413). Stored as
    # exclusions so a role added to the code later is a default automatically. Host is a
    # membership, never a role, so it is never a default. Unknown keys are ignored.
    default_roles_excluded = models.JSONField(default=list, blank=True)
    default_roles_for_self_added = models.BooleanField(default=True)
    # Reviewer conflict-of-interest rules switched OFF for the team materials (#402), by key
    # (``rescue.conflicts.RULES``); stored as exclusions so a new rule is on by default.
    materials_conflicts_off = models.JSONField(default=list, blank=True)
    # The soccer award ranking's own settings (#402): ``top_points`` (30, 27, 25 for the first
    # places), ``base`` (a later place scores ``base - place``) and ``disclosed``. Empty means
    # the published RCJ defaults and not disclosed (``soccer.award_ranking.scoring_for``).
    award_scoring = models.JSONField(default=dict, blank=True)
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
    """One hardcoded staff role (``core.roles.ROLES``), covering the role's whole sport.

    Hosts grant any role; committee members grant the non-committee roles of their own
    sport.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_grants")
    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="staff_grants"
    )
    role = models.CharField(max_length=40)
    granted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament", "role"],
                name="core_staffgrant_user_tournament_role_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.role}"

    def clean(self):
        if self.role not in ROLES:
            raise ValidationError({"role": "Unknown role."})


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


TABLE_TYPE_CHOICES = [("1v1", "1v1"), ("2v2", "2v2"), ("other", "Other")]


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
    table_type = models.CharField(
        max_length=8,
        choices=[("", "None"), *TABLE_TYPE_CHOICES],
        blank=True,
        help_text=(
            "The kind of table this league plays on. New tables of that type start with this "
            "league ticked."
        ),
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
    organizations = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_organizations],
        verbose_name="Organizations / schools",
        help_text=(
            "Schools or clubs the team belongs to (several allowed). Staff only, never shown "
            "publicly."
        ),
    )
    regions = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_regions],
        help_text=(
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


class TeamContact(models.Model):
    """Private roster addresses. Contacts grant team access, never staff rights."""

    class Kind(models.TextChoices):
        MENTOR = "mentor", "Mentor"
        MEMBER = "member", "Member"

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="contacts")
    email = models.EmailField()
    name = models.CharField(max_length=200, blank=True)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.MEMBER)

    class Meta:
        ordering = ["kind", "name", "email", "pk"]
        constraints = [
            models.UniqueConstraint("team", Lower("email"), name="core_teamcontact_email_ci_uniq"),
            models.CheckConstraint(
                condition=models.Q(kind__in=["mentor", "member"]),
                name="core_teamcontact_kind_valid",
            ),
        ]

    def __str__(self):
        return self.name or self.email

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        self.email = self.email.strip().lower()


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
    table_type = models.CharField(
        max_length=8,
        choices=TABLE_TYPE_CHOICES,
        default="other",
        help_text="1v1 or 2v2 for soccer tables; Other for anything else.",
    )
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="fields",
        help_text="Leagues this field may host. Empty means any league.",
    )
    feature_table = models.BooleanField(
        default=False,
        help_text=(
            "The feature table: when a Swiss round is paired, its top pairing is "
            "placed here (if it has a slot), before the other pairings."
        ),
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

    @classmethod
    def usable_by(cls, league) -> models.QuerySet[Field]:
        """Fields of ``league``'s tournament it may use: listing it, or listing no league.

        The one rule for the league's Fields page, the scheduler and auto-place.
        A field matches at most one ``leagues`` join row, so rows never repeat.
        """
        return cls.objects.filter(
            models.Q(leagues=league) | models.Q(leagues__isnull=True),
            tournament_id=league.tournament_id,
        )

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
    """One round of a Swiss stage; created by the fixture generator and the league plan.

    Round 1 is generated with the later rounds as pairing-pending placeholders
    (``paired_at`` empty); pairing a round fills them in and stamps ``paired_at``.
    """

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="stage_rounds")
    index = models.PositiveIntegerField(help_text="1-based round index within the stage.")
    created_at = models.DateTimeField(auto_now_add=True)
    # Defaults to now: a round created with its matches is paired. Only a round planned ahead
    # (pairing-pending rows) is created with ``paired_at=None``.
    paired_at = models.DateTimeField(
        null=True,
        blank=True,
        default=now,
        help_text="When the teams of this round were paired; empty while it is only planned.",
    )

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


class EventBlock(models.Model):
    """A period on the event calendar: a hard block, a soft lunch window, or a note.

    ``date`` and the times are naive wall-clock values in the tournament's time zone, like
    ``FieldAvailability``. ``league`` empty means the block applies to every league (the
    default); a league limits it to that one. Only ``blocked`` stops auto-place; ``lunch``
    is a soft window for meal breaks; ``info`` is a calendar note with no effect.
    """

    class Kind(models.TextChoices):
        BLOCKED = "blocked", "Blocked (nothing is placed)"
        LUNCH = "lunch", "Lunch (soft window)"
        INFO = "info", "Info (a note, no effect)"
        SOFT = "soft", "Soft (avoided, may be used with a warning)"

    class GridAfter(models.TextChoices):
        RESTART = "restart", "Restart the grid at the end of the block"
        KEEP = "keep", "Keep the day's rhythm"
        CUSTOM = "custom", "Restart the grid at a time I choose"

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="event_blocks"
    )
    name = models.CharField(max_length=100)
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.BLOCKED)
    league = models.ForeignKey(
        "core.League",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="event_blocks",
        help_text="Leave empty for a block that applies to every league.",
    )
    grid_after = models.CharField(
        max_length=10,
        choices=GridAfter.choices,
        blank=True,
        default="",
        help_text="Blocked periods only: where the slot grid continues once the block ends.",
    )
    custom_start = models.TimeField(
        null=True,
        blank=True,
        help_text="Where the grid restarts. Only with a custom restart.",
    )
    # Blocks imported from an iCal feed (#411). ``source_event`` is cleared when the occurrence
    # disappears upstream and the block is kept because a host edited it.
    source = models.ForeignKey(
        "core.CalendarFeed",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="blocks",
    )
    source_event = models.ForeignKey(
        "core.ImportedEvent",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="blocks",
    )
    locally_edited = models.BooleanField(
        default=False,
        help_text="A host changed this imported block; the feed no longer updates it.",
    )
    source_note = models.CharField(max_length=200, blank=True)
    public = models.BooleanField(
        default=True,
        help_text="Public blocks may show on team calendars and public pages; turn off to keep this one staff-only.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "starts_at", "id"]
        indexes = [models.Index(fields=["tournament", "date"], name="core_eventblock_tourn_date")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="core_eventblock_ends_after_start",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=["blocked", "lunch", "info", "soft"]),
                name="core_eventblock_kind_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="blocked", grid_after__in=["restart", "keep", "custom"])
                    | (~models.Q(kind="blocked") & models.Q(grid_after=""))
                ),
                name="core_eventblock_grid_after_only_when_blocked",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        grid_after="custom",
                        custom_start__isnull=False,
                        custom_start__gte=models.F("ends_at"),
                    )
                    | (models.Q(custom_start__isnull=True) & ~models.Q(grid_after="custom"))
                ),
                name="core_eventblock_custom_start_when_custom",
            ),
            models.CheckConstraint(
                condition=models.Q(source_event__isnull=True) | models.Q(source__isnull=False),
                name="core_eventblock_source_event_needs_source",
            ),
            models.UniqueConstraint(
                fields=["tournament", "date"],
                condition=models.Q(kind="lunch", league__isnull=True),
                name="core_eventblock_one_global_lunch_per_day",
            ),
            models.UniqueConstraint(
                fields=["tournament", "date", "league"],
                condition=models.Q(kind="lunch", league__isnull=False),
                name="core_eventblock_one_league_lunch_per_day",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.date} {self.starts_at:%H:%M}-{self.ends_at:%H:%M})"

    @property
    def blocks_placement(self) -> bool:
        return self.kind == self.Kind.BLOCKED

    @property
    def imported(self) -> bool:
        return self.source_id is not None

    def applies_to(self, league_id) -> bool:
        return self.league_id is None or self.league_id == league_id

    def clean(self):
        super().clean()
        errors = {}
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            errors["ends_at"] = "End time must be after start time."
        tournament = self.tournament if self.tournament_id else None
        if (
            tournament is not None
            and self.date
            and not tournament.start_date <= self.date <= tournament.end_date
        ):
            errors["date"] = (
                f"The date must be within the tournament "
                f"({tournament.start_date} to {tournament.end_date})."
            )
        if self.league_id and tournament is not None and self.league.tournament_id != tournament.pk:
            errors["league"] = "Choose a league of this tournament."
        if self.kind == self.Kind.BLOCKED:
            if not self.grid_after:
                errors["grid_after"] = "Choose where the grid continues after this block."
        elif self.grid_after:
            errors["grid_after"] = "Only blocked periods have a grid restart."
        if self.grid_after == self.GridAfter.CUSTOM:
            if self.custom_start is None:
                errors["custom_start"] = "Enter the time the grid restarts."
            elif self.ends_at and self.custom_start < self.ends_at:
                errors["custom_start"] = "The grid cannot restart before the block ends."
        elif self.custom_start is not None:
            errors["custom_start"] = "Only a custom restart has a start time."
        if errors:
            raise ValidationError(errors)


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


class UserPreference(models.Model):
    """Per-user, per-tournament UI state (e.g. a list's saved filters). Not audited: personal."""

    user = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="preferences")
    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="user_preferences"
    )
    key = models.CharField(max_length=64)
    value = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament", "key"], name="core_userpreference_user_tournament_key"
            )
        ]

    def __str__(self):
        return f"UserPreference({self.user_id}, {self.tournament_id}, {self.key})"


class TodoDismissal(models.Model):
    """A to-do item a host chose not to do (#386). ``key`` is the engine's stable item key.

    Stored per tournament, so every host sees the same list. Deleting the row undoes it.
    """

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="todo_dismissals"
    )
    key = models.CharField(max_length=160)
    dismissed_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    dismissed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "key"], name="core_tododismissal_tournament_key"
            )
        ]

    def __str__(self):
        return f"TodoDismissal({self.tournament_id}, {self.key})"


for _model, _path in (
    (Tournament, "self"),
    (League, "tournament"),
    (Stage, "league__tournament"),
    (Team, "league__tournament"),
    (TeamContact, "team__league__tournament"),
    (StageEntry, "stage__league__tournament"),
    (StageRound, "stage__league__tournament"),
    (StaffGrant, "tournament"),
    (TournamentMembership, "tournament"),
    (TodoDismissal, "tournament"),
):
    audit_register(_model, tournament=_path)
# ``source_event`` is plumbing: deleting a feed's staged events clears it by SET_NULL.
audit_register(EventBlock, tournament="tournament", exclude_fields=["source_event"])
audit_register(Field, tournament="tournament", m2m_fields={"leagues"})
# Above any tournament: their entries are site-scoped (core.audit.SITE_MODELS). The password
# hash never reaches the log, a login is not a change to the account, and the sidebar's
# sport order is personal UI state.
audit_register_site(User, exclude_fields=["password", "last_login", "nav_sport_order"])
audit_register_site(RegionAdmin)

# Bare imports so migration autodetection sees models living in feature modules.
from core.ical_models import (  # noqa: E402
    CalendarExportLink,
    CalendarFeed,
    CalendarFeedRule,
    CalendarSyncRun,  # noqa: F401
    HandDeletedBlock,
    ImportedEvent,  # noqa: F401
)
from core.mail_models import MailTemplate, OutboundEmail  # noqa: E402, F401
from core.models_volunteer import (  # noqa: E402
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerRole,
)
from core.notification_models import (  # noqa: E402, F401
    NotificationDelivery,
    NotificationOptIn,
    NotificationRecipientState,
    NotificationSettings,
    NotifiedItemState,
    NotifierStatus,
    TeamFollow,
)
from core.shorturl import ShortLink  # noqa: E402, F401
from core.team_event_models import TeamEvent  # noqa: E402

audit_register(NotificationSettings, tournament="tournament")
# Contact and mentor emails stay readable in the log, so "why wasn't I notified" can be traced.
audit_register(NotificationOptIn, tournament="tournament", exclude_fields=["manage_token"])
# The token is a bearer secret and a poll is not a change: neither reaches the log. Creating,
# rotating (``rotated_at``) and revoking are logged.
audit_register(
    CalendarExportLink, tournament="tournament", exclude_fields=["token", "last_used_at"]
)
# The feed URL is a secret and the sync state is written by every sync: neither reaches the log.
audit_register(
    CalendarFeed,
    tournament="tournament",
    exclude_fields=list(CalendarFeed.AUDIT_EXCLUDED),
    m2m_fields={"leagues"},
)
audit_register(CalendarFeedRule, tournament="feed__tournament")
audit_register(HandDeletedBlock, tournament="feed__tournament", exclude_fields=["source_event"])
audit_register(
    TeamEvent,
    tournament="tournament",
    m2m_fields={"leagues", "teams", "staff_referees", "staff_users"},
)
audit_register(VolunteerRole, tournament="tournament")
audit_register(VolunteerEvent, tournament="tournament")
audit_register(VolunteerAssignment, tournament="volunteer__tournament")
# A volunteer's personal data (gender, age, country, the ID in the source system) and free text (notes, preferences) is
# masked like a referee's notes: the trail says it was set, changed or cleared, never what
# it says, so the log holds no more of it than the name and contact a host already sees.
audit_register(
    Volunteer,
    tournament="tournament",
    m2m_fields={"experience"},
    mask_fields=["gender", "age", "country", "notes", "preferences", "external_id"],
    mask_callable="core.audit.redact_for_audit",
)
