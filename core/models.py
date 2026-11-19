import datetime
import logging
import re
import secrets
from dataclasses import dataclass
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import IntegrityError, models, transaction
from django.db.models.functions import Lower, Upper
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils.timezone import now

from core.affiliation import home_region, validate_organizations, validate_regions
from core.audit import audit_register, audit_register_site, audit_scope
from core.regions import region_choices
from core.roles import ROLES

logger = logging.getLogger(__name__)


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
    # Roles NOT given by default to people added to the tournament (#413). Stored as
    # exclusions so a role added to the code later is a default automatically. Host is a
    # membership, never a role, so it is never a default. Unknown keys are ignored.
    default_roles_excluded = models.JSONField(default=list, blank=True)
    default_roles_for_self_added = models.BooleanField(default=True)
    # The soccer award ranking's own settings (#402): ``top_points`` (30, 27, 25 for the first
    # places), ``base`` (a later place scores ``base - place``) and the hand overrides. Empty means
    # the published RCJ defaults (``soccer.award_ranking.scoring_for``).
    award_scoring = models.JSONField(default=dict, blank=True)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    setup_checklist_hidden = models.BooleanField(
        default=False, help_text="An organizer dismissed the dashboard's setup checklist."
    )
    # The setup template this tournament was started from, e.g. "rcj-standard@1" (#310), or
    # "copy:<slug>" for a copy of an earlier tournament. Blank: started from nothing.
    setup_template = models.CharField(max_length=210, blank=True, default="", editable=False)
    # The setup wizard's state (``core.wizard``): empty for a tournament that never had one.
    # Keys: ``enabled``, ``closed`` (the bar was closed), ``current``, ``league`` (the league
    # being walked in the league-settings step) and ``steps`` ({step key: "done" | "skipped"}).
    setup_wizard = models.JSONField(default=dict, blank=True, editable=False)
    # Naive times in ``timezone``, the same on every tournament day.
    day_starts_at = models.TimeField(
        null=True,
        blank=True,
        help_text="When play starts each day, in the tournament's timezone. Optional.",
    )
    day_ends_at = models.TimeField(
        null=True, blank=True, help_text="When play ends each day. Set both times or neither."
    )
    show_join_link_to_members = models.BooleanField(
        "Show the referee join link to members",
        default=True,
        help_text=(
            "Organizers, staff and referees of this tournament see the join link and "
            "QR code on its main page, so they can invite other referees. Organizers "
            "always see it on the Referees page."
        ),
    )
    accept_volunteer_requests = models.BooleanField(
        "Accept volunteer requests",
        default=True,
        help_text=(
            "While the tournament is public, its main page shows everyone a link and "
            "QR code to ask to volunteer as a referee. You approve or decline each "
            "request on the Referees page."
        ),
    )
    volunteers_may_decide_requests = models.BooleanField(
        "Volunteers may decide volunteer requests",
        default=True,
        help_text=(
            "Besides organizers and the committees of the requested leagues' sports, the "
            "tournament's other volunteers may accept or decline a volunteer request."
        ),
    )
    referees_may_decide_requests = models.BooleanField(
        "Referees may decide volunteer requests",
        default=True,
        help_text=(
            "Every referee of the tournament may accept or decline a volunteer request, so "
            "people can be added as they show up. Like any approver who is not an organizer, a "
            "referee can only give the roles they hold themselves."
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

    @property
    def accepts_volunteer_requests(self) -> bool:
        """New volunteer requests are open: the public page offers them and the hosts allow it."""
        return self.accept_volunteer_requests and self.is_public and not self.is_archived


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


class OrganizerRequest(models.Model):
    """A non-admin's request for a tournament, decided by an admin of ``region`` (a slug).

    Carries the create-form fields so approval can prefill the create form;
    the tournament itself only exists once approved.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    requester = models.ForeignKey(User, on_delete=models.CASCADE, related_name="organizer_requests")
    region = models.CharField(max_length=50, choices=region_choices, db_index=True)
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
        help_text="Anything the region admins should know, e.g. who you are and where the tournament takes place.",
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


class JoinLink(models.Model):
    """One of a tournament's join links (R16): a code for ``/join/<code>/``, a label, preset roles.

    Joining through a link makes a volunteer request that people who may decide requests approve
    (the approver's grant cap applies, Q11a). ``role_keys`` only pre-ticks the roles on that
    request. Only a link a host marked ``auto_approve`` skips the approval: the joiner becomes a
    referee and gets the preset roles at once, which is why it is off by default.
    """

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="join_links")
    label = models.CharField(
        max_length=100, help_text='Tells the links apart, e.g. "Referees" or "Volunteers Saturday".'
    )
    code = models.CharField(max_length=JOIN_CODE_LENGTH, unique=True, editable=False)
    role_keys = models.JSONField(
        default=list,
        blank=True,
        help_text="The roles pre-ticked when the request is approved. Never includes host.",
    )
    seed_discipline = models.CharField(max_length=16, blank=True, default="", editable=False)
    auto_approve = models.BooleanField(
        "Auto-approve",
        default=False,
        help_text=(
            "Risky: anyone who opens this link is added at once, with the roles above and no "
            "approval, so anyone the link reaches gets them. Leave it off unless the link is "
            "only shared with people you already trust."
        ),
    )
    active = models.BooleanField(
        default=True, help_text="Off: the link and its QR code stop working."
    )
    revoked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Set when the code was deactivated for good; the code is kept for the audit.",
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.label} ({self.tournament})"

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def approves_at_once(self) -> bool:
        """Auto-approve counts only for a link that gives roles: one with no roles always waits."""
        return bool(self.auto_approve and self.role_keys)

    @property
    def join_disciplines(self) -> list[str]:
        """Disciplines represented by preset roles or a roleless default link."""
        from core.join_links import discipline_label

        sports = {ROLES[key].sport.value for key in self.role_keys if key in ROLES}
        if not self.role_keys:
            if self.seed_discipline:
                sports = {self.seed_discipline}
            else:
                sports = {
                    value
                    for value, _ in League.Type.choices
                    if self.label == discipline_label(value)
                }
        return [value for value, _ in League.Type.choices if value in sports]

    @property
    def enlists_referee(self) -> bool:
        """Whether joining through this link makes a Referee row (VA-04). Referees are a Soccer
        model, so a link for another kind of league does not: one whose roles are all Rescue or
        OnStage roles, or a roleless Rescue or OnStage default link. Roles take precedence;
        otherwise use the saved default discipline, then the legacy label fallback."""
        from core.join_links import discipline_label

        if self.role_keys:
            return any(
                ROLES[k].sport.value == League.Type.SOCCER for k in self.role_keys if k in ROLES
            )
        if self.seed_discipline:
            return self.seed_discipline == League.Type.SOCCER
        others = (v for v, _ in League.Type.choices if v != League.Type.SOCCER)
        return self.label not in {discipline_label(v) for v in others}

    @classmethod
    def create_for(cls, tournament, **fields) -> JoinLink:
        """A new link with a fresh unused code."""
        fields.setdefault("label", "Referees")
        for _ in range(_JOIN_CODE_ATTEMPTS):
            try:
                # Savepoint: a clash must not break a caller's surrounding transaction.
                with transaction.atomic():
                    return cls.objects.create(
                        tournament=tournament, code=generate_join_code(), **fields
                    )
            except IntegrityError:
                continue
        raise IntegrityError("Could not draw an unused join code.")

    def deactivate(self) -> None:
        """Stop the link and its QR code for good (the code is kept for the audit). Only
        :meth:`recreate` makes a link of this label work again, under a fresh code."""
        self.active = False
        self.revoked_at = now()
        self.save(update_fields=["active", "revoked_at"])

    def recreate(self) -> str:
        """A fresh code on a deactivated link; the link is on again."""
        for _ in range(_JOIN_CODE_ATTEMPTS):
            self.code = generate_join_code()
            self.active = True
            self.revoked_at = None
            try:
                with transaction.atomic():
                    self.save(update_fields=["code", "active", "revoked_at"])
            except IntegrityError:
                continue
            return self.code
        raise IntegrityError("Could not draw an unused join code.")


class VolunteerRequest(models.Model):
    """A user's request to volunteer at a tournament, decided by one of its hosts.

    Refereeing is the only volunteer role so far, so approval makes the user a
    referee with the name and leagues given here. Other roles are future work (#189).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DENIED = "denied", "Declined"

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="volunteer_requests"
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="volunteer_requests")
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    leagues = models.ManyToManyField(
        "League", blank=True, related_name="volunteer_requests", help_text="Preferred leagues."
    )
    can_leagues = models.ManyToManyField(
        "League",
        blank=True,
        related_name="+",
        help_text="Leagues they can referee but do not especially want to (R32).",
    )
    referee = models.BooleanField(
        default=True,
        help_text="They can referee: accepting the request also makes them a referee.",
    )
    join_link = models.ForeignKey(
        JoinLink,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="volunteer_requests",
        help_text="The join link they came through, if any.",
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
    #: Largest goal difference a game counts for in the standings; ``None`` = no cap (#433).
    goal_diff_cap: int | None = None
    #: Criteria after points, in order; a team the list cannot separate shares the place (#432).
    tiebreak_order: tuple[str, ...] = ("goal_difference", "head_to_head")


SOCCER_POINTS_WIN_DEFAULT = 3
SOCCER_POINTS_DRAW_DEFAULT = 1
SOCCER_POINTS_LOSS_DEFAULT = 0
# Rules default: a game counts for at most this goal difference (15:3 counts as 13:3). The
# rules change from year to year, so each league carries its own value (#433).
SOCCER_GOAL_DIFF_CAP_DEFAULT = 10

# Standings tiebreak criteria, applied after points in the league's order (#432). The last
# resort (start number, seed, id) is not listed: it only orders teams that must be ordered.
TIEBREAK_CRITERIA = {
    "goal_difference": "goal difference",
    "goals_scored": "goals scored",
    "head_to_head": "head-to-head",
}
TIEBREAK_ORDER_DEFAULT = ["goal_difference", "head_to_head"]


def default_tiebreak_order():
    return list(TIEBREAK_ORDER_DEFAULT)


def validate_tiebreak_order(value):
    """A list of distinct ``TIEBREAK_CRITERIA`` keys (empty is allowed: points only)."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValidationError("The tiebreak order must be a list of criteria.")
    unknown = [v for v in value if v not in TIEBREAK_CRITERIA]
    if unknown:
        raise ValidationError(
            f"Unknown tiebreak criteria: {', '.join(unknown)}. "
            f"Choose from: {', '.join(TIEBREAK_CRITERIA)}."
        )
    if len(set(value)) != len(value):
        raise ValidationError("Each tiebreak criterion can be listed only once.")


#: ``League.table_type`` and ``Field.table_type`` hold a field type's ``code``: a seeded type
#: (``core.field_types.SEED``), a type the organizers added, or ``"other"`` (soccer only; no
#: row, "Other" is always there). Rooms and other locations have no type (``""``).
OTHER_TABLE_TYPE = "other"


class FieldType(models.Model):
    """A kind of field a tournament plays on (LF-01): seeded Soccer 1v1, Soccer 2v2 (soccer
    fields) and Line, Maze (rescue fields), editable under Fields.

    Fields and leagues point to a type by its ``code`` (stable when the type is renamed). The
    standard league list in ``core.league_catalog`` stays in the code and names types by code
    (TP-10); a league has at most one type and a field has one type of its own group (TP-11)."""

    class Group(models.TextChoices):
        SOCCER = "soccer", "Soccer"
        RESCUE = "rescue", "Rescue"

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="field_types")
    group = models.CharField(max_length=10, choices=Group.choices, default=Group.SOCCER)
    code = models.SlugField(max_length=20)
    name = models.CharField(max_length=60)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["tournament", "code"], name="core_fieldtype_tourn_code")
        ]

    def __str__(self):
        return self.name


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

        @classmethod
        def ordered_choices(cls):
            """The types as pickers and filters list them: Rescue, OnStage, Soccer.

            ``choices`` keeps declaration order (it is frozen into migrations).
            """
            return [(t.value, t.label) for t in (cls.RESCUE, cls.ONSTAGE, cls.SOCCER)]

    league_type = models.CharField(
        max_length=16,
        choices=Type.choices,
        default=Type.SOCCER,
        verbose_name="what the league plays",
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
    goal_diff_cap = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        default=SOCCER_GOAL_DIFF_CAP_DEFAULT,
        validators=[MinValueValidator(1)],
        help_text=(
            "Most goals of difference one match counts for in the standings (15:3 counts as "
            "13:3 with 10). Results keep the actual score. Empty = no cap."
        ),
    )
    tiebreak_order = models.JSONField(
        default=default_tiebreak_order,
        validators=[validate_tiebreak_order],
        help_text=(
            "How the standings separate teams level on points, in order: goal_difference, "
            "goals_scored, head_to_head. Teams still level share the place."
        ),
    )
    table_type = models.CharField(
        max_length=20,
        blank=True,
        help_text=(
            "The kind of field this league plays on. New fields of that type start with this "
            "league ticked."
        ),
    )
    catalog_key = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Which standard league of the catalog this is (core.league_catalog).",
    )
    final_ranking_published_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "When an organizer published the league's final ranking (D-V4-14); empty means internal: "
            "the public sees live standings only."
        ),
    )
    final_ranking_published_places = models.JSONField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "The place overrides of the last stage as they were when the final ranking was "
            'published, {"stage": stage id, "places": {team id: place}}. The public sees '
            "these; a later change is an unpublished change."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            _day_window_constraint("core_league"),
            models.UniqueConstraint(
                "tournament", Upper("abbrev"), name="core_league_tournament_abbrev_ci_uniq"
            ),
            models.UniqueConstraint(
                fields=["tournament", "catalog_key"],
                condition=~models.Q(catalog_key=""),
                name="core_league_tournament_catalog_key_uniq",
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
            goal_diff_cap=self.goal_diff_cap,
            tiebreak_order=tuple(self.tiebreak_order),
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


def new_portal_token() -> str:
    """Kept for migration 0064, which names it; teams no longer have a portal token."""
    return secrets.token_urlsafe(32)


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


_DISCORD_RE = re.compile(r"^(?:[a-z0-9_.]{2,32}|[a-z0-9_.]{2,32}#\d{4})$")
_PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def normalize_discord(value: str, *, strict: bool = False) -> str:
    """Strip, drop a leading ``@``, lowercase; ``strict`` also validates (ValidationError)."""
    value = (value or "").strip().removeprefix("@").lower()
    if strict and value and not _DISCORD_RE.fullmatch(value):
        raise ValidationError(
            "Enter a Discord username: 2 to 32 letters, digits, underscores or dots."
        )
    return value


def normalize_phone(value: str, *, strict: bool = False) -> str:
    """Drop spaces, dashes, dots and brackets; a leading ``00`` becomes ``+``."""
    value = re.sub(r"[\s\-.()\[\]]", "", value or "")
    if value.startswith("00"):
        value = "+" + value[2:]
    if strict and value and not _PHONE_RE.fullmatch(value):
        raise ValidationError("Enter the number with its country code, e.g. +49 151 2345678.")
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

        MENTOR = "mentor", "Mentor"
        MEMBER = "member", "Member"

    class ConsentSource(models.TextChoices):
        REGISTRATION = "registration", "Registration"
        CSV_IMPORT = "csv_import", "CSV import"
        IN_PERSON = "in_person", "In person"

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="contacts")
    email = models.EmailField()
    name = models.CharField(max_length=200, blank=True)
    #: The ``key`` of one of the tournament's ``ContactKind`` rows (checked in ``clean``).
    kind = models.CharField(max_length=40, default=Kind.MEMBER.value)
    # Staff-only messaging details (#384), stored only with the contact's consent. Masked
    # in the audit log; purged on archive unless ``keep_after_archive``.
    discord_handle = models.CharField(max_length=40, blank=True, default="")
    phone = models.CharField(
        "Phone / WhatsApp", max_length=20, blank=True, default="", help_text="With country code."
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
        help_text="Keep the Discord handle and phone after the tournament is archived.",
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
                {"consent_at": "Tick the consent box to store a Discord handle or phone."}
            )
        if self.team_id and not self.kind_exists():
            raise ValidationError({"kind": "Choose one of the contact kinds of this tournament."})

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
    """A location: a soccer pitch, a rescue field, a room or another place.

    Empty ``leagues`` means the location may host any league of its group. Field types, the
    feature field and the digit naming rule only concern soccer fields.
    """

    class Group(models.TextChoices):
        SOCCER = "soccer", "Soccer fields"
        RESCUE = "rescue", "Rescue fields"
        ROOM = "room", "Rooms"
        OTHER = "other", "Other locations"

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="fields")
    group = models.CharField(max_length=10, choices=Group.choices, default=Group.SOCCER)
    name = models.CharField(max_length=120)
    short_name = models.CharField(max_length=20)
    table_type = models.CharField(
        max_length=20,
        blank=True,
        default=OTHER_TABLE_TYPE,
        help_text=(
            "The code of one of the tournament's field types of the field's group (Other for "
            "any other soccer field); empty for rooms and other locations."
        ),
    )

    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="fields",
        help_text="Leagues this field may host. Empty means any league.",
    )
    feature_table = models.BooleanField(
        "Feature field",
        default=False,
        help_text=(
            "The feature field: when a Swiss round is paired, its top pairing is "
            "scheduled here (if it has a slot), before the other pairings."
        ),
    )
    is_test = models.BooleanField(
        "Test field",
        default=False,
        help_text=(
            "A field for testing robots, not for matches. Automatic scheduling never uses it; an organizer "
            "can still put a match on it by hand, after a warning."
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

    def save(self, *args, **kwargs):
        # A field's type follows its group: none for shared spaces, Other for an untyped soccer
        # field, and for a rescue field one of the rescue types (the first one when it names
        # none or a soccer code).
        if self.group not in self.TYPED_GROUPS:
            self.table_type = ""
        elif self.group == self.Group.SOCCER:
            self.table_type = self.table_type or OTHER_TABLE_TYPE
        else:
            rescue = list(
                FieldType.objects.filter(
                    tournament_id=self.tournament_id, group=FieldType.Group.RESCUE
                ).values_list("code", flat=True)
            )
            if self.table_type not in rescue:
                self.table_type = rescue[0] if rescue else "line"
        super().save(*args, **kwargs)

    def get_table_type_display(self) -> str:
        """The name of the field's type (a renamed or added type shows its own name). The map is
        read once per field instance; lists call ``core.field_types.attach_labels`` first."""
        from core.field_types import label_for

        return label_for(self)

    #: The location group each league type plays in.
    LEAGUE_GROUPS = {
        League.Type.SOCCER: Group.SOCCER,
        League.Type.RESCUE: Group.RESCUE,
        League.Type.ONSTAGE: Group.OTHER,
    }
    #: Groups of shared venue spaces: a calendar item may use them whatever its league, so every
    #: caller sees them on the calendar.
    SHARED_GROUPS = frozenset({Group.ROOM, Group.OTHER})
    #: Groups whose locations carry a field type; rooms and other locations have none.
    TYPED_GROUPS = frozenset({Group.SOCCER, Group.RESCUE})

    @classmethod
    def group_for(cls, league) -> str:
        """The group of the locations ``league`` plays in."""
        return cls.LEAGUE_GROUPS[league.league_type]

    @property
    def rename_page(self) -> str:
        """Where a host renames this location (named by the importers' clash messages)."""
        if self.group == self.Group.RESCUE:
            return "the Rescue Fields page"
        return "the tournament's Fields page"

    @classmethod
    def usable_by(cls, league) -> models.QuerySet[Field]:
        """Locations of ``league``'s own group it may use: listing it, or listing no league.

        The one rule for the league's Fields page, the scheduler and auto-place.
        A field matches at most one ``leagues`` join row, so rows never repeat.
        """
        return cls.objects.filter(
            models.Q(leagues=league) | models.Q(leagues__isnull=True),
            tournament_id=league.tournament_id,
            group=cls.group_for(league),
        )

    @classmethod
    def for_items(cls, tournament) -> models.QuerySet[Field]:
        """Every location of ``tournament`` a calendar item may use: by group (in ``Group``
        order), then by name."""
        rank = models.Case(
            *(models.When(group=g, then=i) for i, g in enumerate(cls.Group.values)),
            output_field=models.IntegerField(),
        )
        return cls.objects.filter(tournament=tournament).order_by(rank, "name", "pk")

    @classmethod
    def free_short_name(cls, tournament_id, name: str) -> str:
        """``name`` cut to the short-name length, numbered when another location already has it."""
        limit = cls._meta.get_field("short_name").max_length
        taken = set(
            cls.objects.filter(tournament_id=tournament_id).values_list("short_name", flat=True)
        )
        short, n = name[:limit], 1
        while short in taken:
            n += 1
            suffix = f" {n}"
            short = name[: limit - len(suffix)] + suffix
        return short

    def clean(self):
        super().clean()
        if self.group == self.Group.SOCCER:
            errors = {
                attr: f"Field {label} must contain a number."
                for attr, label in (("name", "name"), ("short_name", "short name"))
                if getattr(self, attr) and not re.search(r"\d", getattr(self, attr))
            }
            if errors:
                raise ValidationError(errors)
        # Catches links written past the m2m_changed guard (raw SQL, old data).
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
    # No default: whoever creates a round says whether it is paired (a round created with its
    # matches is, so it gets ``timezone.now()``) or only planned ahead (``None``).
    paired_at = models.DateTimeField(
        null=True,
        blank=True,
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
    """Per-user, per-tournament UI state (e.g. a list's saved filters). Not audited: personal.
    ``tournament`` is null for a site-wide page (the template library)."""

    user = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="preferences")
    tournament = models.ForeignKey(
        Tournament,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="user_preferences",
    )
    key = models.CharField(max_length=64)
    value = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament", "key"], name="core_userpreference_user_tournament_key"
            ),
            models.UniqueConstraint(
                fields=["user", "key"],
                condition=models.Q(tournament__isnull=True),
                name="core_userpreference_user_key_site",
            ),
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


class PlaceOverride(models.Model):
    """An organizer's hand-set place for a team in a stage's table (override of a computed
    outcome, 2026-11-05): the standings position or, for a knockout, the final-ranking place.

    The computed ranking is never changed; this row only changes what is *shown*, next to an
    "overridden" mark. A reason is required; deleting the row is "Reset to computed". Both are
    audit-logged (the reason is in the entry).
    """

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="place_overrides")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="place_overrides")
    place = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    reason = models.CharField(max_length=200)
    set_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["stage", "team"], name="core_placeoverride_stage_team")
        ]

    def __str__(self):
        return f"PlaceOverride({self.stage_id}, {self.team_id}, {self.place})"


class QualifyOverride(models.Model):
    """An organizer's hand-set qualified / not qualified mark for a team against the computed cut
    of a stage (override of a computed outcome, 2026-11-05). The computed cut is never changed;
    this shows next to the "overridden" mark and Advance's pre-ticked picks follow it. Same
    reason, audit and reset rules as ``PlaceOverride``."""

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="qualify_overrides")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="qualify_overrides")
    qualifies = models.BooleanField()
    reason = models.CharField(max_length=200)
    set_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"], name="core_qualifyoverride_stage_team"
            )
        ]

    def __str__(self):
        return f"QualifyOverride({self.stage_id}, {self.team_id}, {self.qualifies})"


for _model, _path in (
    (Tournament, "self"),
    (PlaceOverride, "stage__league__tournament"),
    (QualifyOverride, "stage__league__tournament"),
    (League, "tournament"),
    (Stage, "league__tournament"),
    (StageEntry, "stage__league__tournament"),
    (StageRound, "stage__league__tournament"),
    (StaffGrant, "tournament"),
    (TournamentMembership, "tournament"),
    (TodoDismissal, "tournament"),
):
    audit_register(_model, tournament=_path)
audit_register(Team, tournament="league__tournament")
audit_register(ContactKind, tournament="tournament")
# A contact's Discord handle and phone are masked: the trail says they were set, changed or
# cleared, never what they were (#384). The email stays readable, for tracing.
audit_register(
    TeamContact,
    tournament="team__league__tournament",
    mask_fields=["discord_handle", "phone"],
    mask_callable="core.audit.redact_for_audit",
)
audit_register(Field, tournament="tournament", m2m_fields={"leagues"})
audit_register(VolunteerRequest, tournament="tournament", m2m_fields={"leagues", "can_leagues"})
# The code is a credential, so it never reaches the log.
audit_register(JoinLink, tournament="tournament", exclude_fields=["code"])
# Above any tournament: their entries are site-scoped (core.audit.SITE_MODELS). The password
# hash never reaches the log, a login is not a change to the account, and the sidebar's
# sport order is personal UI state.
audit_register_site(User, exclude_fields=["password", "last_login", "nav_sport_order"])
audit_register_site(RegionAdmin)
# A request exists before its tournament does (it is approved into one), so it is site-scoped.
audit_register_site(OrganizerRequest)

# Bare imports so migration autodetection sees models living in feature modules.
from core.ical_models import (  # noqa: E402
    CalendarExportLink,
)
from core.mail_models import Mailing, MailTemplate, OutboundEmail  # noqa: E402
from core.models_volunteer import (  # noqa: E402
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerRole,
)
from core.notification_models import (  # noqa: E402, F401
    NotificationOptIn,
    NotificationRecipientState,
    NotificationSettings,
    NotifiedItemState,
    NotifierStatus,
    ReminderRule,
    TeamFollow,
)
from core.shorturl import ShortLink  # noqa: E402
from core.team_event_models import (  # noqa: E402
    EventCategory,
    TeamEvent,
    TeamEventReferee,
    TeamEventUser,
)

audit_register(NotificationSettings, tournament="tournament")
# A short link sits above any tournament, so its entries are site-scoped (user OK 2026-11-07,
# ML-09 b). The click counter changes on every visit and is not a change by a person.
audit_register_site(ShortLink, exclude_fields=["click_count"])
# Message templates are audited per tournament (user OK 2026-11-07, ML-09 b). The built-in rows
# without a tournament write no entry; W3-M2-fu copies them into every tournament.
audit_register(MailTemplate, tournament="tournament", unscoped_rows=True)
# A visitor following a team: the address is masked, like a volunteer's personal fields; the
# manage token is a bearer secret and ``events`` is the follow's own trail (user OK 2026-11-07,
# ML-09 b).
audit_register(
    TeamFollow,
    tournament="tournament",
    exclude_fields=["token", "events"],
    mask_fields=["email"],
    mask_callable="core.audit.redact_for_audit",
)
audit_register(Mailing, tournament="tournament")
# The send log is its own record: no automatic entries for every status change, but the
# host's "Send now" / "Don't send" on Outgoing mails writes an entry by hand (``log_change``).
audit_scope(OutboundEmail, tournament="tournament")
audit_register(ReminderRule, tournament="tournament")
# Contact and mentor emails stay readable in the log, so "why wasn't I notified" can be traced.
audit_register(NotificationOptIn, tournament="tournament", exclude_fields=["manage_token"])
audit_register(
    TeamEvent,
    tournament="tournament",
    m2m_fields={"leagues", "teams", "fields"},
)
# The token is a bearer secret and a poll is not a change: neither reaches the log. Creating,
# rotating (``rotated_at``) and revoking are logged.
audit_register(
    CalendarExportLink, tournament="tournament", exclude_fields=["token", "last_used_at"]
)
audit_register(EventCategory, tournament="tournament")
# The people of a calendar item: each seat row is the record (created, role changed, removed),
# as ``soccer.MatchReferee`` is a match's referee; the links are not logged on the item.
audit_register(TeamEventReferee, tournament="teamevent__tournament")
audit_register(TeamEventUser, tournament="teamevent__tournament")
audit_register(FieldType, tournament="tournament")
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
