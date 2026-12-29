"""Reviewers, their reviews and the rubric (blocks, questions, assignments)."""

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from core.activity.audit import created_changes, log_bulk, not_yet_logged
from core.models import League
from core.people.service import held_permissions
from core.roles import REVIEWER_ROLES, ROLES
from documents.models.document import Document
from documents.models.submission import Submission


class Reviewer(models.Model):
    """Grants ``user`` review rights over one league's document submissions. Review assignments
    hang off this per-league row. A role carrying a reviewer permission is mirrored into these
    rows by :func:`sync_reviewer_rows`, the only place that creates them."""

    user = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="reviewer_grants")
    league = models.ForeignKey("core.League", on_delete=models.CASCADE, related_name="reviewers")
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "league"], name="documents_reviewer_one_per_league"
            ),
        ]

    def __str__(self):
        return f"{self.user} reviews {self.league}"


#: The most of one document a Document reviewer can say they review.
MAX_REVIEW_COUNT = 50


class ReviewOffer(models.Model):
    """How many teams' hand-ins of one document a person can review (Ruling AX). They enter it
    on the volunteer form when they wish a Document reviewer role; organizers on the person
    form. Auto-assign gives them at most ``count`` teams of the document
    (``documents.auto_assign``), and none of a document they have no row for."""

    person = models.ForeignKey(
        "core.Person", on_delete=models.CASCADE, related_name="review_offers"
    )
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="review_offers")
    count = models.PositiveSmallIntegerField(validators=[MaxValueValidator(MAX_REVIEW_COUNT)])

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["person", "document"], name="documents_reviewoffer_one_per_document"
            ),
        ]

    def __str__(self):
        return f"{self.person} reviews up to {self.count} of {self.document}"


def sync_reviewer_rows(person, role, *, revoked: bool = False) -> None:
    """Mirror ``person``'s reviewer ``role`` into a ``Reviewer`` row in every league of its sport.

    Each sport has its own reviewer permission (``REVIEWER_ROLES``: ``rescue.reviewer``,
    ``soccer.reviewer``, ``onstage.reviewer``) covering every league of that sport. Called after
    such a role is assigned, after a league is created, and (``revoked=True``, the assignment
    already deleted) after one is taken back; then the sport's rows (and their review
    assignments) go, unless another of the person's roles still carries the permission. Rows
    belong to a sign-in account: a person without one is skipped.
    """
    if person.user_id is None or role.permission not in REVIEWER_ROLES.values():
        return
    league_ids = set(
        League.objects.filter(
            tournament_id=person.tournament_id, league_type=ROLES[role.permission].sport
        ).values_list("pk", flat=True)
    )
    if held_permissions(person=person, role__permission=role.permission).exists():
        Reviewer.objects.bulk_create(
            [Reviewer(user_id=person.user_id, league_id=league_id) for league_id in league_ids],
            ignore_conflicts=True,
        )
        # ignore_conflicts leaves the pks unset: re-read, skipping rows a racing writer logged.
        log_bulk(
            not_yet_logged(
                Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids)
            ),
            action=LogEntry.Action.CREATE,
            changes_for=created_changes,
        )
    elif revoked:
        Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids).delete()
        _sync_coverage_in(league_ids)


def reviewer_league_ids(person) -> set[int]:
    """The leagues of the sports ``person``'s reviewer roles cover: where their account holds the
    ``Reviewer`` rows those roles gave."""
    from core.people.models import RoleAssignment

    keys = RoleAssignment.objects.filter(
        person=person, role__permission__in=REVIEWER_ROLES.values()
    ).values_list("role__permission", flat=True)
    sports = {ROLES[key].sport for key in keys}
    if not sports:
        return set()
    return set(
        League.objects.filter(
            tournament_id=person.tournament_id, league_type__in=sports
        ).values_list("pk", flat=True)
    )


def drop_reviewer_rows(person) -> None:
    """Remove the ``Reviewer`` rows ``person``'s reviewer roles gave their current account,
    before the account is unlinked (``core.people.service.set_account``)."""
    if person.user_id is None or person.pk is None:
        return
    league_ids = reviewer_league_ids(person)
    if not league_ids:
        return
    Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids).delete()
    _sync_coverage_in(league_ids)


def move_reviewer_rows(person, user) -> None:
    """Hand the ``Reviewer`` rows ``person``'s reviewer roles gave their current account to
    ``user``, the account they sign in with from now on (``core.people.service.set_account``): the
    review assignments stay, and the reviews the old account wrote there go along (where
    ``user`` has not reviewed that hand-in itself), so they keep counting."""
    if person.user_id is None or person.pk is None:
        return
    league_ids = reviewer_league_ids(person)
    if not league_ids:
        return
    old = person.user_id
    held = {
        row.league_id: row for row in Reviewer.objects.filter(user=user, league_id__in=league_ids)
    }
    for row in Reviewer.objects.filter(user_id=old, league_id__in=league_ids):
        target = held.get(row.league_id)
        if target is None:
            row.user = user
            row.save(update_fields=["user"])
            continue
        # ``user`` reviews this league already: its row takes the assignments it lacks.
        for assignment in row.block_assignments.all():
            if not ReviewAssignment.objects.filter(
                review_block_id=assignment.review_block_id,
                reviewer=target,
                team_id=assignment.team_id,
            ).exists():
                assignment.reviewer = target
                assignment.save(update_fields=["reviewer"])
        row.delete()
    own = Review.objects.filter(
        reviewer=user, submission__document__league_id__in=league_ids
    ).values("submission_id")
    for review in Review.objects.filter(
        reviewer_id=old, submission__document__league_id__in=league_ids
    ).exclude(submission_id__in=own):
        review.reviewer = user
        review.save(update_fields=["reviewer"])
    _sync_coverage_in(league_ids)


def _sync_coverage_in(league_ids) -> None:
    """Re-read who covers which team in the documents of ``league_ids`` (the assignments of a
    revoked reviewer are gone)."""
    from documents.coverage import sync_coverage

    for config in Document.objects.filter(league_id__in=league_ids):
        sync_coverage(config)


class Review(models.Model):
    """One reviewer's scoring of one team's document submission, upserted on save: one row per
    (submission, reviewer). ``scores`` maps question ids to the reviewer's raw numeric rating
    of a ``scale`` question. ``submitted_at`` stays empty while the reviewer saves partial
    progress; only submitted reviews count toward the document's score. The penalty is
    ``Submission.penalty_percent``, applied once per team, never per reviewer.
    """

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey("core.User", on_delete=models.CASCADE, related_name="reviews")
    scores = models.JSONField(default=dict)
    #: Free text for the organizers only: ``{str(review_block.id): text, "overall": text}``.
    comments = models.JSONField(default=dict, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    #: The newest version of the hand-in when the reviewer last saved or submitted.
    reviewed_version = models.ForeignKey(
        "documents.SubmissionVersion",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    #: Any reopen (a team's resubmission or an organizer's reopen).
    reopened_at = models.DateTimeField(null=True, blank=True)
    #: Last time a team's resubmission touched this review (the daily digest reads it).
    changed_at = models.DateTimeField(null=True, blank=True)
    conflict_declared_at = models.DateTimeField(null=True, blank=True)
    conflict_reason = models.TextField(blank=True, default="")
    reopen_requested_at = models.DateTimeField(null=True, blank=True)
    #: The reviewer no longer covers this team through assignments: kept, but not counted.
    unassigned_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["submission", "reviewer"], name="documents_review_one_per_reviewer"
            ),
        ]

    def __str__(self):
        return f"{self.reviewer} review of {self.submission}"


class ReviewBlock(models.Model):
    """A scorable rubric section within one league's review configuration.

    ``client_key`` is minted once by the browser-side builder (``static/js/review_builder.js``)
    and never regenerated: it is the stable identity ``sync_review_blocks`` diffs the posted
    tree against on every save, since a block added client-side has no pk yet."""

    #: The document this rubric section belongs to; its league is ``document.league``.
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="review_blocks")
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    weight = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=1,
        help_text="0 excludes this block from scoring entirely.",
    )
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "client_key"], name="documents_reviewblock_one_per_key"
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.document.league})"


class ReviewQuestion(models.Model):
    """One scale rubric question (default 1-6, host-configurable bounds)
    within a :class:`ReviewBlock`. ``description`` is the rubric
    text a reviewer reads before voting -- host-authored, sanitized like
    Mail compose bodies (``core.richtext.sanitize_host_html``), NOT the
    team-authored ``sanitize_answer_html`` used for submission answers
    (different trust level, see that module's docstring)."""

    review_block = models.ForeignKey(
        ReviewBlock, on_delete=models.CASCADE, related_name="questions"
    )
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True, default="")
    scale_least = models.IntegerField(default=1)
    scale_most = models.IntegerField(default=6)
    required = models.BooleanField(default=True)
    #: Rubric levels, ranges of points: ``[{"points": ..., "to": ..., "description": ...}]``
    #: (``to`` is optional).
    #: ``None`` keeps the integer scale.
    levels = models.JSONField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "client_key"], name="documents_reviewquestion_one_per_key"
            ),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if (
            self.scale_least is not None
            and self.scale_most is not None
            and self.scale_least >= self.scale_most
        ):
            raise ValidationError({"scale_most": "scale_most must be greater than scale_least."})


class ReviewAssignment(models.Model):
    """Grants one already-granted :class:`~Reviewer`
    the right to score one :class:`ReviewBlock` -- optionally
    narrowed to a single ``team`` (a judging panel covering only certain
    teams); ``team=None`` means "every team in the league" (the common
    case). Several reviewers may share a block and one reviewer may
    cover several blocks -- M2M through this table, not a 1:1 grant.

    Two partial-unique constraints (mirroring ``soccer.Referee``'s
    ``referee_one_account_per_tournament`` pattern) rather than one plain
    ``UniqueConstraint`` on all three fields: a plain constraint would
    let ``team=NULL`` rows collide invisibly on every database that
    treats NULL as distinct (SQLite, PostgreSQL), silently allowing
    duplicate "all teams" grants for the same (block, reviewer)."""

    review_block = models.ForeignKey(
        ReviewBlock, on_delete=models.CASCADE, related_name="assignments"
    )
    reviewer = models.ForeignKey(
        Reviewer, on_delete=models.CASCADE, related_name="block_assignments"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    #: A host named this reviewer for a team they have a conflict of interest with, and
    #: confirmed it (the confirmation is in the activity log).
    conflict_confirmed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "reviewer", "team"],
                condition=models.Q(team__isnull=False),
                name="documents_assignment_one_per_reviewer_block_team",
            ),
            models.UniqueConstraint(
                fields=["review_block", "reviewer"],
                condition=models.Q(team__isnull=True),
                name="documents_assignment_one_per_reviewer_block_all",
            ),
        ]

    def __str__(self):
        scope = f" ({self.team})" if self.team_id else " (all teams)"
        return f"{self.reviewer} on block {self.review_block_id}{scope}"

    def clean(self):
        super().clean()
        if (
            self.team_id
            and self.review_block_id
            and self.team.league_id != self.review_block.document.league_id
        ):
            raise ValidationError(
                {"team": "Team must belong to the review block's league."}  # not translated
            )
        if (
            self.reviewer_id
            and self.review_block_id
            and self.reviewer.league_id != self.review_block.document.league_id
        ):
            raise ValidationError(
                {
                    "reviewer": "Reviewer must be granted for the same league as this block."  # not translated
                }
            )


@receiver(post_save, sender=League)
def _new_league_gets_reviewer_rows(sender, instance, created, raw=False, **kwargs):
    """Reviewer roles cover leagues created after them, whichever path creates the league."""
    if created and not raw and instance.league_type in REVIEWER_ROLES:
        for assignment in held_permissions(
            person__tournament_id=instance.tournament_id,
            person__user__isnull=False,
            role__permission=REVIEWER_ROLES[instance.league_type],
        ).select_related("person", "role"):
            sync_reviewer_rows(assignment.person, assignment.role)


@receiver(post_delete, sender="core.RoleAssignment")
def _taken_role_loses_reviewer_rows(sender, instance, **kwargs):
    """However an assignment goes (taken back, or with its person or role), a reviewer role
    takes its reviewer rows (and their reviews) with it. Cascades delete assignments before
    their person and role, so both can still be read here."""
    from core.models import Person, Role

    role = Role.objects.filter(pk=instance.role_id).first()
    if role is None or role.permission not in REVIEWER_ROLES.values():
        return
    person = Person.objects.filter(pk=instance.person_id).first()
    if person is not None:
        sync_reviewer_rows(person, role, revoked=True)
