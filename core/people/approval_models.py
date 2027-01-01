"""Volunteer application flow: decision records, notes, drafts and the LOC (issue #686)."""

from django.conf import settings
from django.db import models

from core.regions import region_choices


class ApprovalMode(models.TextChoices):
    """What kind of event it is. Standard: the organizers run it. International: the execs run
    it (organizers by another name), with an LOC for the host region, Cvent and visa letters.
    One approval accepts someone in both."""

    REGULAR = "regular", "Standard tournament"
    INTERNATIONAL = "international", "International tournament"


class ApplicationDecision(models.Model):
    """One step of an application: who did what, in which seat (``side``: exec, league or loc),
    with the roles' warnings then and the ``note`` that went with it (a question, an answer, why
    it was handed back or withdrawn). ``roles``: kept from the two-side approval, no longer
    written."""

    class Action(models.TextChoices):
        APPROVE = "approve", "Accepted"
        CHOOSE = "choose", "Accepted, before the acceptance email"
        LEAGUE = "league", "Sent to the league committee"
        HAND_BACK = "hand_back", "Handed back"
        ASK = "ask", "Asked for more information"
        ANSWER = "answer", "Answered"
        WAITLIST = "waitlist", "Put on the waiting list"
        UNLIST = "unlist", "Moved off the waiting list"
        VETO = "veto", "Not accepted"
        LIFT_VETO = "lift_veto", "Reopened"
        WITHDRAW = "withdraw", "Withdrawn"
        # Steps of the two-side approval, in the log of older applications.
        CONFIRM = "confirm", "Confirmed"
        PEER_APPROVE = "peer_approve", "Approved by a volunteer"
        HOLD_EXPIRED = "hold_expired", "Hold expired"
        CHANGED = "changed", "Changed by the volunteer, the hold ended"

    class NoticeState(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        SKIPPED = "skipped", "Skipped"
        CANCELLED = "cancelled", "Cancelled"

    person = models.ForeignKey(
        "core.Person", on_delete=models.CASCADE, related_name="application_decisions"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    action = models.CharField(max_length=12, choices=Action.choices)
    side = models.CharField(max_length=13, blank=True, default="")
    note = models.TextField(blank=True, default="", db_default="", max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    warnings = models.JSONField(default=list, blank=True)
    roles = models.JSONField(default=list, blank=True)
    notice_state = models.CharField(
        max_length=9, blank=True, default="", choices=NoticeState.choices
    )
    notice_sent_at = models.DateTimeField(null=True, blank=True)
    # Why the notice was skipped and whom the skipper asked to look; the to-do shows both.
    # The database default lets the previous version still save decisions after a revert.
    skip_note = models.TextField(blank=True, default="", db_default="", max_length=500)
    skip_asked = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    skipped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["person", "action"])]

    def __str__(self) -> str:
        return f"{self.action} on person {self.person_id}"


class PersonComment(models.Model):
    """A note on an application, read by everyone who can decide it. Older notes that were for
    one side only stay with the organizers."""

    class Visibility(models.TextChoices):
        SHARED = "shared", "Everyone who can decide"
        LOCAL = "local", "Organizers only (was: local approvers)"
        INTERNATIONAL = "international", "Organizers only (was: international approvers)"

    person = models.ForeignKey("core.Person", on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    body = models.TextField(max_length=2000)
    visibility = models.CharField(
        max_length=13, choices=Visibility.choices, default=Visibility.SHARED
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"Comment on person {self.person_id}"


class ApplicationDraft(models.Model):
    """What a volunteer typed on the volunteer form but has not sent yet: one per volunteer."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="application_drafts"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="application_drafts"
    )
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_reminded_at = models.DateTimeField(null=True, blank=True)
    last_reminded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "user"], name="core_application_draft_one_per_user"
            )
        ]

    def __str__(self) -> str:
        return f"Draft of user {self.user_id} in tournament {self.tournament_id}"


class UnconfirmedApplication(models.Model):
    """An application sent without signing in, until the mailed link confirms the address
    (``core.people.unconfirmed``). ``data`` is the form as posted. ``token_hash``: the hash of
    the link's token; the token itself is only in the mail."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="unconfirmed_applications"
    )
    join_link = models.ForeignKey(
        "core.JoinLink", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    email = models.EmailField()
    token_hash = models.CharField(max_length=64, unique=True)
    data = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self) -> str:
        return f"Unconfirmed application {self.pk} in tournament {self.tournament_id}"


#: The approval steps a tournament switches on one by one, as fields of ``Tournament``. An organizer
#: checks every application first, whatever is on.
APPROVAL_STEPS = ("committees_accept", "loc_decides", "acceptance_email_step")
#: What each preset of the settings page sets them to.
STEP_PRESETS = {
    "international": dict.fromkeys(APPROVAL_STEPS, True),
    "basic": dict.fromkeys(APPROVAL_STEPS, False),
}


class ApprovalGroup(models.Model):
    """A group the execs choose, by ``kind``: the junior execs of an international event, who hold
    the volunteer permissions there (``core.scopes.junior_execs``), or its LOC (local organizing
    committee). The members of the LOC decide the applications from their ``region`` and may write notes on the others
    (``core.people.approvers``). Without a region they decide nobody and give no roles, but still
    read and note the applications, confirm the beds with their proofs of travel and write to the
    volunteers (``core.people.accommodation.confirms_beds``); so does every group while
    ``Tournament.loc_decides`` is off. In a standard event without that step it grants nothing."""

    class Kind(models.TextChoices):
        LOC = "approvers", "LOC"
        JUNIOR_EXECS = "junior_execs", "Junior execs"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="approval_groups"
    )
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.LOC)
    region = models.CharField(
        "Region",
        max_length=50,
        choices=region_choices,
        blank=True,
        default="",
        help_text="The host region: the LOC decides its volunteers. Empty: they decide nobody and "
        "give no roles, but write notes, confirm beds and write to volunteers.",
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["tournament", "name"], name="core_approval_group_name")
        ]

    def __str__(self) -> str:
        return self.name


class ApprovalGroupMember(models.Model):
    group = models.ForeignKey(ApprovalGroup, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="approval_groups"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["group", "user"], name="core_approval_group_member")
        ]

    def __str__(self) -> str:
        return f"User {self.user_id} in group {self.group_id}"
