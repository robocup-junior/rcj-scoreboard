"""factory-boy factories for the interviews models."""

import factory
from django.utils import timezone

from interviews.management.commands.seed_interviews_demo import RUBRIC  # 6 + 6 + 10 = 22 points


class InterviewTemplateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "interviews.InterviewTemplate"

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    name = factory.Sequence(lambda n: f"Interview template {n}")
    rubric = factory.LazyFunction(lambda: [dict(block) for block in RUBRIC])


class InterviewFactory(factory.django.DjangoModelFactory):
    """An interview with the two-block ``RUBRIC`` unless ``rubric=[]``."""

    class Meta:
        model = "interviews.Interview"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")

    @classmethod
    def _create(cls, model_class, *args, rubric=RUBRIC, **kwargs):
        from interviews.rubric import sync_interview_rubric

        interview = super()._create(model_class, *args, **kwargs)
        sync_interview_rubric(interview, rubric)
        return interview


def interviewer_user(tournament, sport="soccer"):
    """A new user holding ``sport``'s interviewer role in ``tournament``."""
    from core.models import StaffGrant
    from core.tests.factories import UserFactory

    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role=f"{sport}.interviewer")
    return user


def score_by_title(interview, team, interviewer, points, *, submitted=True, assign=True, **extra):
    """``interviewer``'s score of ``team``: ``points`` maps question titles to points."""
    from interviews.models import InterviewAssignment, InterviewQuestion, InterviewScore

    if assign:
        InterviewAssignment.objects.get_or_create(
            interview=interview, team=team, interviewer=interviewer
        )
    ids = {
        q.title: str(q.pk)
        for q in InterviewQuestion.objects.filter(review_block__interview=interview)
    }
    return InterviewScore.objects.create(
        interview=interview,
        team=team,
        interviewer=interviewer,
        scores={ids[title]: value for title, value in points.items()},
        submitted_at=timezone.now() if submitted else None,
        **extra,
    )
