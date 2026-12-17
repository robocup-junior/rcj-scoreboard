"""Team interviews: a league's interview with its rubric, the interviewers assigned to its
teams, and their scores. Templates (a site library and each tournament's copies) are the
starting points, as document types are for documents.

The rubric rows mirror ``documents.ReviewBlock``/``ReviewQuestion`` field for field (and
``related_name``), so the duck-typed rubric helpers of ``documents`` work on an interview."""

import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from core.activity.audit import audit_register
from core.models import League
from core.people.service import held_permissions
from core.roles import INTERVIEWER_ROLE_KEYS, ROLES


class InterviewSettings(models.Model):
    """The settings of an interview, and a template's defaults for them. Length, teams per
    interview, mixing and buffers are stored and shown; scheduling reads them later."""

    interviewers_per_team = models.PositiveSmallIntegerField(
        default=2, validators=[MinValueValidator(1), MaxValueValidator(10)]
    )
    duration_minutes = models.PositiveSmallIntegerField(
        default=15, validators=[MinValueValidator(1), MaxValueValidator(240)]
    )
    #: With 2 or more, the teams talk to each other; each team is still scored on its own.
    teams_per_interview = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(4)]
    )
    #: Whether one interview may hold teams of several leagues of the same sport.
    mix_leagues = models.BooleanField(default=False)
    #: Free time before the team's next match or run starts.
    buffer_before_minutes = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(240)]
    )
    #: Free time after the interview before the team's next match or run.
    buffer_after_minutes = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(240)]
    )
    counts_toward_ranking = models.BooleanField(default=True)

    class Meta:
        abstract = True


#: The setting fields a template gives an interview.
SETTING_FIELDS = (
    "interviewers_per_team",
    "duration_minutes",
    "teams_per_interview",
    "mix_leagues",
    "buffer_before_minutes",
    "buffer_after_minutes",
    "counts_toward_ranking",
)


class InterviewTemplate(InterviewSettings):
    """A reusable starting point for interviews: the site library (``tournament`` null) and a
    tournament's own copies. An interview made from a template copies it once."""

    tournament = models.ForeignKey(
        "core.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="interview_templates",
    )
    #: The site template a tournament copy was made from.
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    #: The template's stable identity: a copy keeps its source's, a copy in the library gets its
    #: own. Scoring graphs name an interview by it (``documents.graphs.templates``). Never shown.
    uid = models.UUIDField(
        default=uuid.uuid4,
        #: A row inserted without one (the release before this one) still gets a uid.
        db_default=models.Func(function="gen_random_uuid", output_field=models.UUIDField()),
        editable=False,
    )
    #: Blank for everyone, else a league type: offered only in that sport's leagues.
    audience = models.CharField(
        max_length=16,
        blank=True,
        default="",
        choices=[("", "Everyone"), *League.Type.choices],
        verbose_name="For",
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    #: The review builder's payload (``documents.rubric.sync_rubric``); empty for no rubric.
    rubric = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["tournament_id", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["uid"],
                condition=models.Q(tournament__isnull=True),
                name="interviews_interviewtemplate_site_uid_uniq",
            )
        ]

    def __str__(self):
        return self.name


class Interview(InterviewSettings):
    """An interview of a league: its rubric (``review_blocks``) and settings. A league may have
    several. ``calendar_items``: the drafts or items the Schedule step made for it, replaced
    when it is scheduled again."""

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="interviews")
    template = models.ForeignKey(
        InterviewTemplate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="interviews",
    )
    name = models.CharField(max_length=120, default="Interview")
    calendar_items = models.ManyToManyField(
        "core.TeamEvent", blank=True, related_name="interview_sources"
    )
    description = models.TextField(blank=True, default="")

    def __str__(self):
        return f"{self.name} ({self.league})"


class InterviewBlock(models.Model):
    """A rubric section of an interview (as ``documents.ReviewBlock``). ``client_key`` is minted
    by the rubric builder and is the identity the sync diffs against."""

    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name="review_blocks")
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    weight = models.DecimalField(max_digits=6, decimal_places=2, default=1)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["interview", "client_key"], name="interviews_block_one_per_key"
            ),
        ]

    def __str__(self):
        return self.title


class InterviewQuestion(models.Model):
    """One rubric question of an interview block (as ``documents.ReviewQuestion``)."""

    review_block = models.ForeignKey(
        InterviewBlock, on_delete=models.CASCADE, related_name="questions"
    )
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True, default="")
    scale_least = models.IntegerField(default=1)
    scale_most = models.IntegerField(default=6)
    required = models.BooleanField(default=True)
    #: Rubric levels: ``[{"points": ..., "to": ..., "description": ...}]``; ``None`` keeps the
    #: integer scale.
    levels = models.JSONField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "client_key"], name="interviews_question_one_per_key"
            ),
        ]

    def __str__(self):
        return self.title


class InterviewAssignment(models.Model):
    """An interviewer assigned to interview one team. ``conflict_confirmed``: an organizer
    assigned them although a conflict of interest was found."""

    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name="assignments")
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, related_name="interview_assignments"
    )
    interviewer = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="interview_assignments"
    )
    conflict_confirmed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["interview", "team", "interviewer"], name="interviews_assignment_once"
            ),
        ]

    def __str__(self):
        return f"{self.interviewer} interviews {self.team}"

    def clean(self):
        if self.team_id and self.interview_id and self.team.league_id != self.interview.league_id:
            raise ValidationError({"team": "The team is not in the interview's league."})


class InterviewScore(models.Model):
    """One interviewer's scores of one team. ``scores``: ``{question id: points}``;
    ``comments``: ``{block id: text, "overall": text}``, for organizers only. A score counts
    when it is submitted, has no declared conflict and its assignment still exists."""

    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name="scores")
    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="interview_scores")
    interviewer = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="interview_scores"
    )
    scores = models.JSONField(default=dict, blank=True)
    comments = models.JSONField(default=dict, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    conflict_declared_at = models.DateTimeField(null=True, blank=True)
    conflict_reason = models.TextField(blank=True, default="")
    reopened_at = models.DateTimeField(null=True, blank=True)
    reopen_requested_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["interview", "team", "interviewer"], name="interviews_score_once"
            ),
        ]

    def __str__(self):
        return f"{self.interviewer} score of {self.team}"


for _model, _path, _unscoped in (
    # NULL tournament: the site library, which is not audited (as the checklist library).
    (InterviewTemplate, "tournament", True),
    (Interview, "league__tournament", False),
    (InterviewBlock, "interview__league__tournament", False),
    (InterviewQuestion, "review_block__interview__league__tournament", False),
    (InterviewAssignment, "interview__league__tournament", False),
    (InterviewScore, "interview__league__tournament", False),
):
    audit_register(_model, tournament=_path, unscoped_rows=_unscoped)


def drop_lost_interview_assignments(person, user_id=None) -> None:
    """Delete the interview assignments ``person``'s account (or ``user_id``) holds in the
    leagues where the person no longer carries the interviewer role nor the committee role (who
    may be assigned by hand) of the league's sport. A committee role limited to leagues counts
    only in those. Cases: role taken back or limited to other leagues, person declined, or
    account unlinked when ``user_id`` is the old account."""
    user_id = user_id or person.user_id
    if user_id is None:
        return
    sports = {ROLES[key].sport for key in INTERVIEWER_ROLE_KEYS}
    whole, leagues = set(), set()
    if user_id == person.user_id:
        keys = INTERVIEWER_ROLE_KEYS | {f"{sport}.committee" for sport in sports}
        held = held_permissions(person=person, role__permission__in=keys)
        for key, limited, league_id in held.values_list("role__permission", "limited", "leagues"):
            if not limited:
                whole.add(key.split(".")[0])
            elif league_id is not None:
                leagues.add(league_id)
    InterviewAssignment.objects.filter(
        interviewer_id=user_id,
        interview__league__tournament_id=person.tournament_id,
        interview__league__league_type__in=sports - whole,
    ).exclude(interview__league_id__in=leagues).delete()


@receiver(post_delete, sender="core.RoleAssignment")
def _taken_role_loses_interview_assignments(sender, instance, **kwargs):
    """An interviewer role taken back (however its assignment goes) takes the person's interview
    assignments in that sport's leagues with it, unless another role still carries it. Runs in
    the transaction of the delete."""
    from core.models import Person, Role

    role = Role.objects.filter(pk=instance.role_id).first()
    person = Person.objects.filter(pk=instance.person_id).first()
    if role is not None and person is not None and role.permission in INTERVIEWER_ROLE_KEYS:
        drop_lost_interview_assignments(person)
