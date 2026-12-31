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
        from interviews.templates_lib import sync_interview_rubric

        interview = super()._create(model_class, *args, **kwargs)
        sync_interview_rubric(interview, rubric)
        return interview


def interviewer_user(tournament, sport="soccer"):
    """A new user holding ``sport``'s interviewer role in ``tournament``."""
    from core.tests.factories import UserFactory
    from tests.helpers import give_permission

    user = UserFactory()
    give_permission(user, tournament, f"{sport}.interviewer")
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


def interview_item(interview, teams, start, *, minutes=15, users=(), linked=True):
    """The calendar item the Schedule step makes for ``teams`` of ``interview``: it names
    ``users`` and is linked to the interview. ``linked=False``: one entered by hand."""
    import datetime

    from core.models import TeamEvent

    item = TeamEvent.objects.create(
        tournament=interview.league.tournament,
        kind="interview",
        name=f"{interview.name}: {', '.join(team.name for team in teams)}",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=minutes),
    )
    item.teams.set(teams)
    item.staff_users.set(users)
    if linked:
        interview.calendar_items.add(item)
    return item
