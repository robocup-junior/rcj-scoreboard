"""Tournaments, their hosts and staff grants, and requests for a new tournament."""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.timezone import now

from core.models.hours import (
    TimeWindow,
    _day_window_constraint,
    _day_window_errors,
    _time_window,
    validate_timezone,
)
from core.models.users import User
from core.people.approval_models import ApprovalMode
from core.people.visa_models import VisaLettersBy
from core.regions import region_choices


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
    #: The language role names and other texts for volunteers are written in, and the ones they are
    #: translated into (core.i18n.content). No choices: a new language needs no migration.
    main_language = models.CharField(max_length=10, default="en", db_default="en")
    other_languages = models.JSONField(default=list, db_default=[], blank=True)
    # Legacy: League.scoring() no longer falls back to these. Only the CatiGoal
    # import still uses them -- it writes them when it creates a tournament and
    # the refresh reads them back as the default when the tournament has no
    # Soccer league yet. Do not add new readers; a follow-up will move that
    # default onto the import settings and drop the columns.
    points_win = models.PositiveSmallIntegerField(default=3)
    points_draw = models.PositiveSmallIntegerField(default=1)
    points_loss = models.PositiveSmallIntegerField(default=0)
    # The roles people added to the tournament get by default (#413): the built-in roles
    # (``core.people.builtin_roles.ensure_builtin_roles``) a host left ticked. Host is a membership, never a
    # role, so it is never a default.
    default_roles = models.ManyToManyField("core.Role", blank=True, related_name="+")
    default_roles_for_self_added = models.BooleanField(default=True)

    class PeopleSource(models.TextChoices):
        STANDALONE = "standalone", "Entered here"
        SLOT_MANAGER = "slot_manager", "Slot manager"

    people_source = models.CharField(
        "People come from",
        max_length=16,
        choices=PeopleSource.choices,
        default=PeopleSource.STANDALONE,
        help_text=(
            "Entered here: volunteers apply on this site. Slot manager: volunteers apply in the "
            "slot manager; join links still add people on site."
        ),
    )
    slot_manager_season = models.PositiveSmallIntegerField(
        "Slot manager season",
        null=True,
        blank=True,
        help_text="The season year in the slot manager, e.g. 2027.",
    )
    # The soccer award ranking's hand overrides (#402): ``overrides`` (a team's total) and
    # ``gameplay_overrides`` (a team's gameplay points), each ``{team id: {value, reason}}``. Table 1
    # is the Places node of the league's Overall graph.
    award_scoring = models.JSONField(default=dict, blank=True)
    goes_live_on = models.DateField(null=True, blank=True)
    is_archived = models.BooleanField(default=False)
    # The policy used at the last archive, not whether any personal data remains today.
    archived_without_deletion = models.BooleanField(default=False, db_default=False, editable=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    setup_checklist_hidden = models.BooleanField(
        default=False, help_text="An organizer dismissed the dashboard's setup checklist."
    )
    # The setup template this tournament was started from, e.g. "rcj-standard@1" (#310), or
    # "copy:<slug>" for a copy of an earlier tournament. Blank: started from nothing.
    setup_template = models.CharField(max_length=210, blank=True, default="", editable=False)
    # The setup wizard's state (``core.setup.wizard``): empty for a tournament that never had one.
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
            "Organizers see every join link as a QR code in an Invite people card on the "
            "main page. Staff and referees see the links of their own sport (and links with "
            "no sport), and so do volunteers who may accept applications. Organizers always "
            "find the links under People, Join links."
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
    approval_mode = models.CharField(
        "Approval mode",
        max_length=13,
        choices=ApprovalMode.choices,
        default=ApprovalMode.REGULAR,
        db_default=ApprovalMode.REGULAR,
        help_text="International tournament: the execs, the LOC, Cvent registration and visa letters.",
    )
    committees_accept = models.BooleanField(
        "League committees choose their volunteers",
        default=False,
        db_default=False,
        help_text=(
            "On: the organizers check every application first and send it to a league committee, "
            "which accepts it or hands it back. Off: the organizers accept volunteers themselves."
        ),
    )
    volunteer_applications_close_on = models.DateField(
        "Volunteer applications close on",
        null=True,
        blank=True,
        help_text="Applications after this date are marked late.",
    )
    draft_reminder_days = models.PositiveSmallIntegerField(
        "Draft reminder after days",
        null=True,
        blank=True,
        help_text="Remind volunteers with an unsent draft after this many days. Empty: never.",
    )
    # The days volunteers give their availability for (``core.calendar.hours.availability_days``):
    # the tournament's days and as many before (set-up) and after (tear-down). The beds offered
    # follow them. db_default here and on the accommodation fields below: code that doesn't know
    # these columns (the previous release) can still add tournaments (docs/deploy.md).
    availability_days_before = models.PositiveSmallIntegerField(
        "Availability days before the tournament",
        default=0,
        db_default=0,
        validators=[MaxValueValidator(14)],
        help_text="Volunteers can also say they help this many days before the first day.",
    )
    availability_days_after = models.PositiveSmallIntegerField(
        "Availability days after the tournament",
        default=0,
        db_default=0,
        validators=[MaxValueValidator(14)],
        help_text="Volunteers can also say they help this many days after the last day.",
    )
    tshirts_enabled = models.BooleanField(
        "Volunteers get a T-shirt",
        default=True,
        db_default=True,
        help_text="Off: the volunteer form and the checklist do not ask for a T-shirt size.",
    )
    visa_letters_offered = models.BooleanField(
        "Offer visa invitation letters",
        default=False,
        db_default=False,
        help_text="On: the volunteer form asks who needs one. Only site and region admins turn "
        "this on.",
    )
    symposium_enabled = models.BooleanField(
        "Ask about the RoboCup Symposium",
        default=False,
        db_default=False,
        help_text="On: the volunteer form asks who will attend it.",
    )
    cvent_due_on = models.DateField(
        "Register by",
        null=True,
        blank=True,
        help_text="The last day to register. Nobody is withdrawn automatically after it.",
    )
    registration_reminder_days = models.PositiveSmallIntegerField(
        "Registration reminder: days before the deadline",
        null=True,
        blank=True,
        help_text="Empty: only when someone sends it.",
    )
    accommodation_reminder_days = models.PositiveSmallIntegerField(
        "Accommodation reminder: days before the deadline",
        null=True,
        blank=True,
        help_text="Empty: only when someone sends it.",
    )
    volunteer_chat_url = models.URLField(
        "Discord invitation",
        blank=True,
        default="",
        db_default="",
        help_text="Linked in the messages Accepted and Not accepted. Empty: not mentioned.",
    )
    visa_letters_by = models.CharField(
        "Who sends visa letters?",
        max_length=10,
        choices=VisaLettersBy.choices,
        default=VisaLettersBy.CVENT,
        db_default=VisaLettersBy.CVENT,
        help_text="Cvent (international tournaments only): the request goes along with the Cvent file. "
        "The organizers: the page Visa letters opens under People, where they upload a letter for "
        "each volunteer who asked.",
    )
    # On site (Shape 6): each is off until the organizers turn it on; the page Check-in shows
    # what is on. db_default: the previous release leaves these columns out of its INSERT while
    # a deploy or a rollback runs.
    checkin_enabled = models.BooleanField(
        "Check volunteers in on site",
        default=False,
        db_default=False,
        help_text="On: volunteers are checked in at the tournament's check-in points (arrival, "
        "each day, referee training).",
    )
    checkin_reminder_before = models.BooleanField(
        "Email volunteers the day before they first check in",
        default=True,
        db_default=True,
        help_text="Says where and when to check in. Only while check-in is on.",
    )
    checkin_reminder_at = models.TimeField(
        "Email volunteers who are not checked in at",
        null=True,
        blank=True,
        help_text="On each day they said they help, in the tournament's time zone. Someone who "
        "starts later gets it half an hour after their start. Empty: no email.",
    )
    vouchers_enabled = models.BooleanField(
        "Food vouchers",
        default=False,
        db_default=False,
        help_text="On: the page Check-in records who collected their food voucher on each day.",
    )
    asks_dietary = models.BooleanField(
        "Ask for dietary and special requirements",
        default=False,
        db_default=False,
        help_text="On: the volunteer form asks for them. Only the organizers, the LOC and "
        "those who manage all volunteers see them; the caterer gets counts of the "
        "dietary requirements without names.",
    )
    # Accommodation (Shape 4): off until the organizers turn it on under People > Accommodation >
    # Blocks; the beds themselves are the tournament's ``accommodation_blocks``.
    accommodation_enabled = models.BooleanField(
        "Volunteers can ask for a bed",
        default=False,
        db_default=False,
        help_text="On: volunteers ask for a bed on the nights they need one, and the bed "
        "confirmers confirm it.",
    )
    accommodation_total_beds = models.PositiveIntegerField(
        "Total beds per night",
        null=True,
        blank=True,
        help_text="The real beds: confirming more on a night asks first. "
        "Empty: the beds of the top-level blocks added up.",
    )
    #: The nights whose total differs from ``accommodation_total_beds``: the ISO date a night
    #: starts on → its beds.
    accommodation_night_beds = models.JSONField(default=dict, db_default={}, blank=True)
    # How soon the volunteer to-dos are due (core.people.response_times): per kind, days after
    # what started the wait and a date; the sooner wins, neither set: no due time. db_default on
    # the days: the previous release leaves these columns out of its INSERT while a deploy or a
    # rollback runs, and a NULL there would mean no due time rather than the default.
    todo_applications_days = models.PositiveSmallIntegerField(
        null=True, blank=True, default=3, db_default=3
    )
    todo_applications_by = models.DateField(null=True, blank=True)
    todo_notices_days = models.PositiveSmallIntegerField(
        null=True, blank=True, default=2, db_default=2
    )
    todo_notices_by = models.DateField(null=True, blank=True)
    todo_enquiries_days = models.PositiveSmallIntegerField(
        null=True, blank=True, default=2, db_default=2
    )
    todo_enquiries_by = models.DateField(null=True, blank=True)
    todo_retractions_days = models.PositiveSmallIntegerField(
        null=True, blank=True, default=7, db_default=7
    )
    todo_retractions_by = models.DateField(null=True, blank=True)
    todo_changes_days = models.PositiveSmallIntegerField(
        null=True, blank=True, default=7, db_default=7
    )
    todo_changes_by = models.DateField(null=True, blank=True)
    pending_digest_sent_on = models.DateField(null=True, blank=True)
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
    def uses_slot_manager(self) -> bool:
        """Volunteers apply in the slot manager, not on this site's volunteer form."""
        return self.people_source == self.PeopleSource.SLOT_MANAGER

    @property
    def accepts_volunteer_requests(self) -> bool:
        """New volunteer requests are open: the public page offers them and the hosts allow it
        (never when volunteers apply in the slot manager)."""
        return (
            self.accept_volunteer_requests
            and self.is_public
            and not self.is_archived
            and not self.uses_slot_manager
        )


class TournamentMembership(models.Model):
    """A tournament host. Every narrower right comes from a role with a ``permission``."""

    class Role(models.TextChoices):
        HOST = "host", "Host"

    class Area(models.TextChoices):
        LEAGUES = "leagues", "League Exec"
        VOLUNTEERS = "volunteers", "Volunteer Exec"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tournament_memberships")
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=10, choices=Role.choices)
    #: What an exec looks after. Every exec has the same rights; this says whom to ask and who
    #: gets the daily mail about applications.
    area = models.CharField(
        max_length=10, choices=Area.choices, blank=True, default="", db_default=""
    )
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


@receiver(post_save, sender=Tournament)
def _start_role_list(sender, instance, created, raw=False, **kwargs):
    """Every new tournament, however it is made, starts with its built-in roles and every
    permission role a default; the create form then stores the host's ticks. Fixture loads
    (``raw``) bring their own rows."""
    if created and not raw:
        from core.people.default_roles import start_role_list

        start_role_list(instance)
