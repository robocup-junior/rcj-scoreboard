import datetime
import re
import secrets
from dataclasses import dataclass
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from auditlog.registry import auditlog
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import IntegrityError, models, transaction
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


@dataclass(frozen=True)
class TimeWindow:
    """Daily playing hours, naive times in the tournament's timezone."""

    starts_at: datetime.time
    ends_at: datetime.time

    def __str__(self):
        return f"{self.starts_at:%H:%M}-{self.ends_at:%H:%M}"


def _day_window_constraint(prefix):
    """Both day bounds or neither, and the day ends after it starts."""
    return models.CheckConstraint(
        condition=(
            models.Q(day_starts_at__isnull=True, day_ends_at__isnull=True)
            | models.Q(
                day_starts_at__isnull=False,
                day_ends_at__isnull=False,
                day_ends_at__gt=models.F("day_starts_at"),
            )
        ),
        name=f"{prefix}_day_window_valid",
    )


def _day_window_errors(starts_at, ends_at) -> dict[str, str]:
    """Friendly ``clean()`` errors for the rule ``_day_window_constraint`` enforces."""
    if starts_at is None and ends_at is None:
        return {}
    if starts_at is None:
        return {"day_starts_at": "Set when the day starts too, or clear both."}
    if ends_at is None:
        return {"day_ends_at": "Set when the day ends too, or clear both."}
    if ends_at <= starts_at:
        return {"day_ends_at": "The day must end after it starts."}
    return {}


def _time_window(obj) -> TimeWindow | None:
    if obj.day_starts_at is None or obj.day_ends_at is None:
        return None
    return TimeWindow(obj.day_starts_at, obj.day_ends_at)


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


# No 0/O, 1/I/L: the code is read off a screen or a printed QR caption and typed in.
JOIN_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
JOIN_CODE_LENGTH = 8
_JOIN_CODE_RE = re.compile(rf"[{JOIN_CODE_ALPHABET}]{{{JOIN_CODE_LENGTH}}}")
_JOIN_CODE_ATTEMPTS = 5


def generate_join_code() -> str:
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(JOIN_CODE_LENGTH))


def normalize_join_code(raw) -> str | None:
    """Uppercase ``raw`` and drop spaces and dashes; None unless it is then a well-formed code."""
    code = re.sub(r"[\s-]", "", raw or "").upper()
    return code if _JOIN_CODE_RE.fullmatch(code) else None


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
    setup_checklist_hidden = models.BooleanField(
        default=False, help_text="A host dismissed the dashboard's setup checklist."
    )
    # Naive times in ``timezone``, the same on every tournament day.
    day_starts_at = models.TimeField(
        null=True,
        blank=True,
        help_text="When play starts each day, in the tournament's timezone. Optional.",
    )
    day_ends_at = models.TimeField(
        null=True, blank=True, help_text="When play ends each day. Set both times or neither."
    )
    join_code = models.CharField(
        max_length=JOIN_CODE_LENGTH,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        help_text="Referee self-join code for /join/<code>/. Empty means joining is off.",
    )
    show_join_link_to_members = models.BooleanField(
        "Show the referee join link to members",
        default=True,
        help_text=(
            "Hosts, editors and referees of this tournament see the join link and "
            "QR code on its main page, so they can invite other referees. Hosts "
            "always see it on the Referees page."
        ),
    )
    accept_volunteer_requests = models.BooleanField(
        "Accept volunteer requests",
        default=True,
        help_text=(
            "While the tournament is public, its main page shows everyone a link and "
            "QR code to ask to volunteer as a referee. You approve or deny each "
            "request on the Referees page."
        ),
    )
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
            _day_window_constraint("core_tournament"),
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
        errors = _day_window_errors(self.day_starts_at, self.day_ends_at)
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "End date cannot be before start date."
        if errors:
            raise ValidationError(errors)
        self._sync_archived_at()

    def time_window(self) -> TimeWindow | None:
        return _time_window(self)

    def _sync_archived_at(self):
        if self.is_archived and not self.archived_at:
            self.archived_at = now()
        elif not self.is_archived and self.archived_at:
            self.archived_at = None

    def rotate_join_code(self) -> str:
        """Turn joining on with a fresh code; any earlier code stops working."""
        for _ in range(_JOIN_CODE_ATTEMPTS):
            self.join_code = generate_join_code()
            try:
                # Savepoint: a clash must not break a caller's surrounding transaction.
                with transaction.atomic():
                    self.save(update_fields=["join_code", "updated_at"])
            except IntegrityError:
                continue
            return self.join_code
        raise IntegrityError("Could not draw an unused join code.")

    def disable_join(self) -> None:
        self.join_code = None
        self.save(update_fields=["join_code", "updated_at"])

    @property
    def accepts_volunteer_requests(self) -> bool:
        """New volunteer requests are open: the public page offers them and the hosts allow it."""
        return self.accept_volunteer_requests and self.is_public and not self.is_archived


class TournamentMembership(models.Model):
    """A user's role in one tournament.

    REFEREE is view-only and is kept after the referee is deleted or deactivated:
    memberships double as the record of who took part.
    """

    class Role(models.TextChoices):
        HOST = "host", "Host"
        EDITOR = "editor", "Editor"
        REFEREE = "referee", "Referee"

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
                condition=models.Q(role__in=["host", "editor", "referee"]),
                name="core_tournamentmembership_role_valid",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.tournament} ({self.get_role_display()})"

    @classmethod
    def ensure_referee(cls, user, tournament) -> TournamentMembership:
        """Give ``user`` the REFEREE role unless they already hold any role here."""
        membership, _ = cls.objects.get_or_create(
            user=user, tournament=tournament, defaults={"role": cls.Role.REFEREE}
        )
        return membership


class OrganizerRequest(models.Model):
    """A non-admin's request for a tournament, decided by an admin of ``region``.

    Carries the create-form fields so approval can prefill the create form;
    the tournament itself only exists once approved.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    requester = models.ForeignKey(User, on_delete=models.CASCADE, related_name="organizer_requests")
    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="organizer_requests")
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200)
    start_date = models.DateField()
    end_date = models.DateField()
    timezone = models.CharField(max_length=63, validators=[validate_timezone])
    description = models.TextField(blank=True, default="")
    message = models.TextField(
        blank=True,
        default="",
        max_length=2000,
        help_text="Anything the region admins should know, e.g. who you are and where the event takes place.",
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    tournament = models.OneToOneField(
        Tournament,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="organizer_request",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["requester", "slug"],
                condition=models.Q(status="pending"),
                name="core_organizerrequest_one_pending_per_slug",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "approved", "declined"]),
                name="core_organizerrequest_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="core_organizerrequest_end_date_gte_start_date",
            ),
        ]

    def __str__(self):
        return f"{self.name} by {self.requester} ({self.get_status_display()})"

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "End date cannot be before start date."})


class VolunteerRequest(models.Model):
    """A user's request to volunteer at a tournament, decided by one of its hosts.

    Refereeing is the only volunteer role so far, so approval makes the user a
    referee with the name and leagues given here. Other roles are future work (#189).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DENIED = "denied", "Denied"

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="volunteer_requests"
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="volunteer_requests")
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    leagues = models.ManyToManyField(
        "League", blank=True, related_name="volunteer_requests", help_text="Preferred leagues."
    )
    note = models.TextField(
        blank=True, default="", max_length=1000, help_text="Free text from the volunteer."
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "user"],
                condition=models.Q(status="pending"),
                name="core_volunteerrequest_one_pending",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "approved", "denied"]),
                name="core_volunteerrequest_status_valid",
            ),
        ]

    def __str__(self):
        return f"{self.user} at {self.tournament} ({self.get_status_display()})"

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"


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
    # NULL day bounds inherit the tournament's daily window; it is both or neither.
    day_starts_at = models.TimeField(
        null=True,
        blank=True,
        help_text=(
            "When play starts each day. Set both times to give this league its own hours, "
            "or leave both blank to use the tournament's."
        ),
    )
    day_ends_at = models.TimeField(null=True, blank=True, help_text="When play ends each day.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            _day_window_constraint("core_league"),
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

    def clean(self):
        super().clean()
        errors = _day_window_errors(self.day_starts_at, self.day_ends_at)
        if errors:
            raise ValidationError(errors)

    def time_window(self) -> TimeWindow | None:
        """The league's own daily window, else the tournament's, else ``None``."""
        return _time_window(self) or self.tournament.time_window()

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


for _model in (
    Tournament,
    OrganizerRequest,
    VolunteerRequest,
    League,
    Stage,
    Team,
    StageEntry,
    StageRound,
):
    auditlog.register(_model)

# Bare imports so migration autodetection sees models living in feature modules.
from core.mail_models import MailTemplate, OutboundEmail  # noqa: E402, F401
from core.shorturl import ShortLink  # noqa: E402, F401
