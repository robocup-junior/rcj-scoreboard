"""Team interviews: a league's interview with its rubric, the interviewers assigned to its
teams, and their scores. Templates (a site library and each tournament's copies) are the
starting points, as document types are for documents.

The rubric rows and the scores share their abstract bases (``documents.models.judging``) and
``related_name`` with those of a document, so the rubric helpers of ``documents`` work on both."""

import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from core.activity.audit import audit_register
from core.activity.tags import ACCESS, Tags
from core.models import League
from core.people.service import held_permissions
from core.roles import INTERVIEWER_ROLE_KEYS, ROLES
from documents.models.judging import JudgeSheet, RubricBlock, RubricQuestion


class InterviewSettings(models.Model):
    """The settings of an interview, and a template's defaults for them. The Schedule tab
    (``interviews.schedule``) plans with the length, teams per interview, mixing and buffers."""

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


class InterviewBlock(RubricBlock):
    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name="review_blocks")

    class Meta(RubricBlock.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["interview", "client_key"], name="interviews_block_one_per_key"
            ),
        ]


class InterviewQuestion(RubricQuestion):
    review_block = models.ForeignKey(
        InterviewBlock, on_delete=models.CASCADE, related_name="questions"
    )

    class Meta(RubricQuestion.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "client_key"], name="interviews_question_one_per_key"
            ),
        ]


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


class InterviewScore(JudgeSheet):
    """One interviewer's scores of one team. It counts when it is submitted, has no declared
    conflict and its assignment still exists (``interviews.scoring.counting_scores_qs``)."""

    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name="scores")
    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="interview_scores")
    interviewer = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="interview_scores"
    )
    scores = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["interview", "team", "interviewer"], name="interviews_score_once"
            ),
        ]

    def __str__(self):
        return f"{self.interviewer} score of {self.team}"


# The site library's rows (tournament NULL) are not audited.
audit_register(InterviewTemplate, unscoped_rows=True)
audit_register(Interview, tournament="league__tournament")
audit_register(InterviewBlock, InterviewScore, tournament="interview__league__tournament")
audit_register(InterviewQuestion, tournament="review_block__interview__league__tournament")
audit_register(InterviewAssignment, tournament="interview__league__tournament", tags=Tags(ACCESS))


def drop_lost_interview_assignments(person, user_id=None) -> None:
    """Delete the interview assignments ``person``'s account (or ``user_id``) holds in the
    leagues of each sport where the person no longer carries the interviewer role nor the
    committee role (who may be assigned by hand): role taken back, person declined, or account
    unlinked when ``user_id`` is the old account."""
    user_id = user_id or person.user_id
    if user_id is None:
        return
    sports = {ROLES[key].sport for key in INTERVIEWER_ROLE_KEYS}
    held = set()
    if user_id == person.user_id:
        keys = INTERVIEWER_ROLE_KEYS | {f"{sport}.committee" for sport in sports}
        held = {
            key.split(".")[0]
            for key in held_permissions(person=person, role__permission__in=keys).values_list(
                "role__permission", flat=True
            )
        }
    lost = sports - held
    InterviewAssignment.objects.filter(
        interviewer_id=user_id,
        interview__league__tournament_id=person.tournament_id,
        interview__league__league_type__in=lost,
    ).delete()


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
