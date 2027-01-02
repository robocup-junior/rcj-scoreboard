"""Volunteer application flow: the approval sides, decision records, comments, drafts and the
approver groups (issue #686, shapes 1 and 8)."""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy


class Side(models.TextChoices):
    """The side of an international approval: the local organizers or the international ones."""

    LOCAL = "local", pgettext_lazy("side of an approval", "Local")
    INTERNATIONAL = "international", pgettext_lazy("side of an approval", "International")


class ApprovalMode(models.TextChoices):
    """Regular: one approval accepts. International: an approval holds until the other side
    confirms or vetoes, or the hold runs out into that approval."""

    REGULAR = "regular", _("Regular")
    INTERNATIONAL = "international", _("International")


class ApplicationDecision(models.Model):
    """One step of an application's approval: who did what, and the roles' warnings then.
    ``roles``: the ids of the roles picked with an approval that starts a hold, given if the
    hold runs out (``core.people.approval.expire_holds``); empty on every other step."""

    class Action(models.TextChoices):
        APPROVE = "approve", pgettext_lazy("step of an application", "Approved")
        CONFIRM = "confirm", pgettext_lazy("step of an application", "Confirmed")
        PEER_APPROVE = "peer_approve", _("Approved by a volunteer")
        VETO = "veto", _("Vetoed")
        LIFT_VETO = "lift_veto", _("Veto lifted")
        WAITLIST = "waitlist", _("Put on the waiting list")
        UNLIST = "unlist", _("Put back to Waiting")
        HOLD_EXPIRED = "hold_expired", _("Hold expired")
        CHANGED = "changed", _("Changed by the volunteer, the hold ended")

    class NoticeState(models.TextChoices):
        PENDING = "pending", pgettext_lazy("rejection notice", "Pending")
        SENT = "sent", pgettext_lazy("rejection notice", "Sent")
        SKIPPED = "skipped", pgettext_lazy("rejection notice", "Skipped")
        CANCELLED = "cancelled", pgettext_lazy("rejection notice", "Cancelled")

    person = models.ForeignKey(
        "core.Person", on_delete=models.CASCADE, related_name="application_decisions"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    action = models.CharField(max_length=12, choices=Action.choices)
    side = models.CharField(max_length=13, blank=True, default="", choices=Side.choices)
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
    """A comment on an application, seen by the approvers of its visibility."""

    class Visibility(models.TextChoices):
        SHARED = "shared", _("All approvers")
        LOCAL = "local", _("Local approvers")
        INTERNATIONAL = "international", _("International approvers")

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
        return f"Comment on person {self.person_id}"  # not translated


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
        return f"Draft of user {self.user_id} in tournament {self.tournament_id}"  # not translated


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
        return (
            f"Unconfirmed application {self.pk} "  # not translated
            f"in tournament {self.tournament_id}"
        )


class ApprovalGroup(models.Model):
    """A named group of volunteers, by ``kind``: approvers of the applications of one side, or
    junior execs, who approve for the international side and edit every role's description
    while the tournament's approval mode is international (``core.people.approvers.group_sides``,
    ``core.people.role_edit``). Organizers add the members by hand."""

    class Kind(models.TextChoices):
        APPROVERS = "approvers", _("Approvers")
        JUNIOR_EXECS = "junior_execs", _("Junior execs")

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="approval_groups"
    )
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.APPROVERS)
    # The side an approvers group approves for. A junior execs group's is unused: it approves
    # for the international side.
    side = models.CharField(max_length=13, choices=Side.choices, default=Side.LOCAL)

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
        return f"User {self.user_id} in group {self.group_id}"  # not translated
