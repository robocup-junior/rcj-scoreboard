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
from django_countries.fields import CountryField


def validate_timezone(value):
    """Reject values that are not valid IANA timezone names."""
    # Three separate clauses, not a single tuple-except — ruff 0.15
    # format reformats the tuple form to the parenless Py2-looking
    # comma form on Python 3.14. Splitting survives the formatter.
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError:
        raise ValidationError(f"'{value}' is not a valid IANA timezone.") from None
    except KeyError:
        raise ValidationError(f"'{value}' is not a valid IANA timezone.") from None
    except ValueError:
        raise ValidationError(f"'{value}' is not a valid IANA timezone.") from None


class UserManager(BaseUserManager):
    """Manager with email (not username) as the required identifier."""

    @staticmethod
    def _normalize_email_full(email):
        """Lowercase the entire email address, not just the domain."""
        email = BaseUserManager.normalize_email(email)
        return email.lower()

    def _create_user_object(self, email, password, **extra_fields):
        if not email:
            raise ValueError("email is required")
        email = self._normalize_email_full(email)
        user = self.model(email=email, **extra_fields)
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

    def create_user(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    create_user.alters_data = True  # type: ignore[attr-defined]

    async def acreate_user(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return await self._acreate_user(email, password, **extra_fields)

    acreate_user.alters_data = True  # type: ignore[attr-defined]

    def create_superuser(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self._create_user(email, password, **extra_fields)

    create_superuser.alters_data = True  # type: ignore[attr-defined]

    async def acreate_superuser(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return await self._acreate_user(email, password, **extra_fields)

    acreate_superuser.alters_data = True  # type: ignore[attr-defined]

    def get_by_natural_key(self, email):
        """Case-insensitive lookup so login works regardless of casing."""
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": email})

    async def aget_by_natural_key(self, email):
        """Async case-insensitive lookup matching get_by_natural_key."""
        return await self.aget(**{f"{self.model.USERNAME_FIELD}__iexact": email})


class User(AbstractUser):
    """Custom user with email as the login identifier.

    USERNAME_FIELD is ``email``; the inherited ``username`` column is
    kept but optional (blank=True, default="").
    ``external_ref`` is a JSON bag for future ecosystem-sync IDs.
    Email is always stored lowercased (see ``save``).
    """

    email = models.EmailField(unique=True, blank=False)
    username = models.CharField(max_length=150, blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = UserManager()

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                name="core_user_email_ci_uniq",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = UserManager._normalize_email_full(self.email)
        # The admin's JSONField form coerces an empty textarea to None, but
        # this column is NOT NULL with a dict default. Restore {} so clearing
        # the box saves cleanly instead of raising an IntegrityError.
        if self.external_ref is None:
            self.external_ref = {}
        super().save(*args, **kwargs)


class Region(models.Model):
    """Geographic bucket for tournaments. Created by site admins only."""

    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=200, unique=True)
    country_codes = CountryField(multiple=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class RegionAdmin(models.Model):
    """Through-model granting a user admin rights over a region."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="region_admin_roles")
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name="admins")
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "region"],
                name="core_regionadmin_user_region_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.region}"


class Tournament(models.Model):
    """A competition event owned by a region.

    ``is_public`` defaults to False so exposure is opt-in (privacy-first).
    ``slug`` is unique site-wide and used in the public URL ``/t/<slug>/``.
    """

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
        # If the caller uses update_fields and _sync_archived_at changed
        # archived_at, ensure it's included — otherwise Django writes only
        # the listed fields and the DB CheckConstraint fires.
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "is_archived" in update_fields:
            update_fields = set(update_fields)
            update_fields.add("archived_at")
            kwargs["update_fields"] = list(update_fields)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = {}
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "End date cannot be before start date."
        if errors:
            raise ValidationError(errors)

        self._sync_archived_at()

    def _sync_archived_at(self):
        """Auto-synchronise archived_at with is_archived.

        Called from both clean() and save() so that all code paths
        (admin forms, API views, management commands, direct ORM)
        keep the two fields consistent. The DB CheckConstraint is
        the hard safety net underneath.
        """
        if self.is_archived and not self.archived_at:
            from django.utils import timezone as tz

            self.archived_at = tz.now()
        elif not self.is_archived and self.archived_at:
            self.archived_at = None


class TournamentMembership(models.Model):
    """Grants a user a role (host or editor) within a tournament."""

    class Role(models.TextChoices):
        HOST = "host", "Host"
        EDITOR = "editor", "Editor"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tournament_memberships")
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=10, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tournament"],
                name="core_tournamentmembership_user_tournament_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["host", "editor"]),
                name="core_tournamentmembership_role_valid",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.tournament} ({self.get_role_display()})"


@dataclass(frozen=True)
class LeagueScoring:
    """Resolved points scheme + bye score for a league (override or inherited).

    Duck-types as the ``tournament``-shaped scheme argument that
    ``Match.auto_points_for`` and the standings/validation code already expect
    (``points_win``/``points_draw``/``points_loss``), plus the league-specific
    ``bye_home_goals``."""

    points_win: int
    points_draw: int
    points_loss: int
    bye_home_goals: int


SOCCER_POINTS_WIN_DEFAULT = 3
SOCCER_POINTS_DRAW_DEFAULT = 1
SOCCER_POINTS_LOSS_DEFAULT = 0


class League(models.Model):
    """A competition category within a tournament (e.g. 'Infrared')."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="leagues")
    name = models.CharField(max_length=100)
    abbrev = models.CharField(
        max_length=10,
        validators=[
            RegexValidator(
                r"^[A-Z0-9]+$",
                "Use uppercase letters and digits only.",
            )
        ],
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

    class RescueSubleague(models.TextChoices):
        """A Rescue league is deterministic: it competes in exactly one of
        the source CMS's five leagues (rcj-rescue-cms-1/leagues.json), not
        an arbitrary mix of stage types. Choosing one here drives which
        stages get auto-provisioned (rescue.league_provisioning) instead
        of leaving stage creation to be figured out by hand each time."""

        LINE = "line", "Rescue Line"
        LINE_ENTRY = "line_entry", "Rescue Line Entry"
        MAZE = "maze", "Rescue Maze"
        MAZE_ENTRY = "maze_entry", "Rescue Maze Entry"
        SIMULATION = "simulation", "Rescue Simulation"

    rescue_subleague = models.CharField(
        max_length=16,
        choices=RescueSubleague.choices,
        blank=True,
        default="",
        help_text="Rescue only: which of the five source leagues this competes in.",
    )
    # Soccer-only scoring. NULL means "not configured"; Rescue/OnStage ignore
    # these fields. LeagueForm/Admin require them for soccer leagues and keep
    # them blank for non-soccer leagues.
    points_win = models.PositiveSmallIntegerField(null=True, blank=True)
    points_draw = models.PositiveSmallIntegerField(null=True, blank=True)
    points_loss = models.PositiveSmallIntegerField(null=True, blank=True)
    bye_home_goals = models.PositiveSmallIntegerField(
        default=10,
        help_text="Goals credited to the present team in a bye win (away gets 0).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            models.UniqueConstraint(
                "tournament",
                Upper("abbrev"),
                name="core_league_tournament_abbrev_ci_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_league_tournament_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "order"],
                name="core_league_tournament_order_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.tournament})"

    def save(self, *args, **kwargs):
        if self.abbrev:
            self.abbrev = self.abbrev.upper()
        super().save(*args, **kwargs)

    def scoring(self) -> LeagueScoring:
        """Soccer scoring scheme for this league.

        Rescue and OnStage do not use win/draw/loss points. Soccer leagues
        should carry explicit values; the defaults below are a defensive
        fallback for legacy/direct-ORM rows that bypass forms.
        """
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
    """An ordered phase within a league (e.g. 'Round 1', 'Semi-Finals')."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        OPEN = "open", "Open"
        COMPLETE = "complete", "Complete"

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="stages")
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField()
    league_app = models.CharField(
        max_length=32,
        help_text="Which per-league app owns this stage's config (e.g. 'soccer').",
    )
    stage_type = models.CharField(
        max_length=32,
        help_text="Interpreted by league_app. Soccer: round_robin | swiss | single_elim.",
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "order"],
                name="core_stage_league_order_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "open", "complete"]),
                name="core_stage_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["league_app", "stage_type"],
                name="core_stage_app_type_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.league.name})"


class Team(models.Model):
    """A team registered in a league of a tournament.

    ``external_ref`` is a JSON bag for future ecosystem-sync IDs
    (rcj-slot-manager, robocup-global). Mentor and members fields
    carry PII about minors; they are member-only in the serializer
    layer (#12) and never exposed in public views.
    """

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
            models.UniqueConstraint(
                fields=["league", "name"],
                name="core_team_league_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["league", "start_number"],
                condition=models.Q(start_number__isnull=False),
                name="core_team_league_start_number_uniq",
            ),
        ]

    def __str__(self):
        return self.name


def _wrong_tournament(rows, tournament_id):
    """Return the subset of ``rows`` whose ``tournament_id`` differs
    from the given ``tournament_id``. Accepts any iterable of model
    instances with a ``tournament_id`` attribute, or a queryset.
    Returns a list ordered by ``name`` for stable error messages.

    Used by Venue.clean(), _VenueAdminForm.clean(), and the M2M
    signal to centralize the cross-tournament invariant check (#13).
    """
    if hasattr(rows, "exclude"):
        return list(rows.exclude(tournament_id=tournament_id).order_by("name"))
    return sorted(
        (r for r in rows if r.tournament_id != tournament_id),
        key=lambda r: r.name,
    )


class Venue(models.Model):
    """A physical field/pitch in the tournament.

    ``leagues`` is empty when the venue can host any league in the
    tournament. The invariant "linked leagues share the venue's
    tournament" is enforced by ``Venue.clean()`` (for callers that
    run ``full_clean()``) and by the ``m2m_changed`` signal below
    (for direct manager mutations such as ``venue.leagues.add(...)``).
    """

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="venues")
    name = models.CharField(
        max_length=120,
        validators=[
            RegexValidator(
                r"\d",
                "Venue name must contain a number.",
            )
        ],
        help_text="Must contain a number, e.g. 'Field 1'.",
    )
    short_name = models.CharField(
        max_length=20,
        validators=[
            RegexValidator(
                r"\d",
                "Venue short name must contain a number.",
            )
        ],
        help_text="Must contain a number, e.g. 'F1'.",
    )
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="venues",
        help_text="Leagues this venue may host. Empty means any league.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_venue_tournament_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        """Reject leagues that don't belong to this venue's tournament.

        The cross-tournament invariant ``Venue.leagues ⊆ Venue
        .tournament.leagues`` cannot be expressed as a CheckConstraint
        because it spans the M2M through table. Enforce it here for
        any caller that runs ``full_clean()`` (admin form, ModelForm)
        and complement it with the ``m2m_changed`` signal below for
        callers that mutate ``venue.leagues`` directly via the manager.

        Skips the M2M check on unsaved instances (``pk is None``) since
        the M2M through-table cannot reference an unsaved row; the
        m2m_changed signal covers the post-save manager path.
        """
        super().clean()
        if self.tournament_id is None or self.pk is None:
            return
        wrong = _wrong_tournament(self.leagues.all(), self.tournament_id)
        if wrong:
            names = ", ".join(lg.name for lg in wrong)
            raise ValidationError(
                {
                    "leagues": (
                        "All linked leagues must belong to the venue's "
                        f"tournament. Wrong tournament: {names}."
                    )
                }
            )


class StageEntry(models.Model):
    """Frozen stage participation — SSOT for standings and fixtures.

    Stage membership is decoupled from ``League.teams`` so mid-tournament
    edits to the league roster never retroactively corrupt a
    previously-played stage's fixtures or standings. ``frozen_at`` is
    set by fixture generation (#20); until then it is null.

    Deleting a ``Team`` is blocked while a ``StageEntry`` references it
    (``PROTECT``); use ``status=withdrawn`` to remove a team from play
    without touching matches that have already been scheduled.
    """

    class Status(models.TextChoices):
        # ``active`` — eligible for pairing and counted in standings.
        # ``withdrawn`` — operator-set; already-played matches keep
        #                 results, scheduled ones convert to forfeits
        #                 (#16). Excluded from future pairings.
        # ``advanced`` — set by fixture auto-seeding (#20) when the team
        #                qualified into the next stage.
        # ``eliminated`` — set by fixture auto-seeding (#20) when the
        #                  team did not qualify.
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
                fields=["stage", "team"],
                name="core_stageentry_stage_team_uniq",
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
        indexes = [
            models.Index(
                fields=["stage", "group"],
                name="core_stageentry_group_idx",
            ),
        ]

    def __str__(self):
        return f"{self.team} @ {self.stage} ({self.get_status_display()})"

    def clean(self):
        """Reject entries where team and stage belong to different leagues.

        StageEntry has independent FKs to Stage and Team, so the database
        cannot express 'team.league == stage.league' as a CheckConstraint.
        Form/serializer enforcement lives in #13/#14; this hook catches the
        admin-form path and any caller that goes through ``full_clean()``.
        Raw ``.save()`` or ``.update()`` still bypass this — those are
        operator-owned paths that the host is expected to use deliberately.

        Uses the descriptors (``self.stage`` / ``self.team``) rather than
        the ``_id`` fields, so the invariant fires even when the FKs are
        assigned to *unsaved* related objects (``StageEntry(stage=Stage(
        league=...), team=Team(league=...))``) — a code path that bulk
        import scripts and form processing pipelines may hit before the
        first ``save()``.
        """
        super().clean()
        errors = {}
        try:
            stage = self.stage
            team = self.team
        except Stage.DoesNotExist:
            stage = team = None
        except Team.DoesNotExist:
            stage = team = None
        if stage is not None and team is not None and stage.league_id != team.league_id:
            errors["team"] = "Team's league must match the stage's league."
        if errors:
            raise ValidationError(errors)


@receiver(m2m_changed, sender=Venue.leagues.through)
def _validate_venue_leagues_invariant(sender, instance, action, pk_set, reverse, **kwargs):
    """Block cross-tournament Venue.leagues additions at the M2M layer.

    Fires for forward and reverse manager mutations:
    - Forward: ``venue.leagues.add(...)`` / ``.set(...)`` -> instance is
      a Venue, pk_set contains League pks, reverse is False.
    - Reverse: ``league.venues.add(...)`` / ``.set(...)`` -> instance is
      a League, pk_set contains Venue pks, reverse is True.

    Only the ``pre_add`` action can introduce new cross-tournament
    rows; ``pre_remove`` / ``pre_clear`` only delete and so are
    benign. Raw through-table writes bypass this signal by design --
    ``Venue.clean()`` is the safety net for callers that subsequently
    invoke ``full_clean()``.
    """
    if action != "pre_add" or not pk_set:
        return
    if reverse:
        # instance is League; pk_set is venue pks.
        candidates = Venue.objects.filter(pk__in=pk_set)
        wrong = _wrong_tournament(candidates, instance.tournament_id)
    else:
        # instance is Venue; pk_set is league pks.
        if instance.tournament_id is None:
            return
        candidates = League.objects.filter(pk__in=pk_set)
        wrong = _wrong_tournament(candidates, instance.tournament_id)
    if wrong:
        names = ", ".join(r.name for r in wrong)
        raise ValueError(f"Cannot link Venue to leagues from a different tournament: {names}")


class StageRound(models.Model):
    """One round of a bracketed/structured stage.

    Generic across league types: any stage whose matches group naturally
    into rounds (Swiss, Single Elimination, and — in the future —
    Round-Robin with a persisted round index) can reference a
    ``StageRound`` via ``Match.stage_round``. Swiss (#22) is the first
    consumer; RR/SE leave ``stage_round`` null for now.

    Rows are created by fixture generators (never by hand) and held as
    durable audit objects. ``Match.stage_round`` uses
    ``on_delete=RESTRICT`` — a direct ``StageRound.delete()`` fails
    while matches still reference it, but a common-ancestor delete
    (Stage, League, or Tournament) sweeps both sides in one pass.
    """

    stage = models.ForeignKey(
        Stage,
        on_delete=models.CASCADE,
        related_name="stage_rounds",
    )
    index = models.PositiveIntegerField(
        help_text="1-based round index within the stage.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["stage", "index"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "index"],
                name="core_stageround_stage_index_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(index__gte=1),
                name="core_stageround_index_positive",
            ),
        ]

    def __str__(self):
        return f"{self.stage} round {self.index}"


class PendingToast(models.Model):
    """Cross-user flash toast, drained on the recipient's next authed
    request by :func:`core.context_processors.pending_toasts`.

    ``delivered_at`` is a "shown at least once" marker, not an
    acknowledgement. Delivered rows are kept for a short audit tail and
    purged later by an out-of-scope management command.
    """

    class Level(models.TextChoices):
        INFO = "info", "Info"
        SUCCESS = "success", "Success"
        WARNING = "warning", "Warning"
        ERROR = "error", "Error"

    recipient = models.ForeignKey(
        "core.User",
        on_delete=models.CASCADE,
        related_name="pending_toasts",
    )
    level = models.CharField(max_length=16, choices=Level.choices)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["recipient", "delivered_at"])]
        constraints = [
            # TextChoices on its own does not create a DB constraint —
            # it only adds form-level validation. We want bad producer
            # values refused at the DB boundary so the
            # ``_LEVEL_MAP.get(..., INFO)`` fallback in the context
            # processor only exists to survive historical rows, not to
            # paper over live producer bugs.
            models.CheckConstraint(
                condition=models.Q(level__in=["info", "success", "warning", "error"]),
                name="core_pendingtoast_level_in_choices",
            ),
        ]

    def __str__(self):
        return (
            f"PendingToast({self.recipient.email}, {self.level}, "
            f"created={self.created_at:%Y-%m-%d %H:%M})"
        )


# Audit-log registration. Kept at module bottom so the import fires
# after each target model class is fully defined.
#
# Tournament: issue #10.
# League, Stage: issue #11 — shrinks #38's scope by one model (Stage).
# Team: issue #12 — shrinks #38's scope by one more model.
# Remaining #38 targets (Match, StageEntry, Referee, ApiToken) are
# unchanged.
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Tournament)
auditlog.register(League)
auditlog.register(Stage)
auditlog.register(Team)
auditlog.register(StageEntry)
auditlog.register(StageRound)

# soccer.Match registration lives next to the model in soccer/models.py
# so that the auditlog import happens after its declaration.

# Mail feature — models physically live in core/mail_models.py (alongside
# core/mail_views.py, per the migration plan's file layout). Bare import
# for migration-autodetection, same reason as rescue/models.py's bottom
# imports of rescue/{cabinet,documents,surveys}.py.
from core.mail_models import MailTemplate, OutboundEmail  # noqa: E402, F401

# Short URL feature — model + views live in core/shorturl.py (small,
# self-contained feature file, same file-layout convention as Mail's
# core/mail_models.py split). Bare import for migration-autodetection.
from core.shorturl import ShortLink  # noqa: E402, F401
