"""Template helper for the team portal home's survey cards."""

from django import template
from django.urls import reverse
from django.utils import timezone

from documents.models import Survey, SurveyAnswer

register = template.Library()


@register.filter(name="targeted_surveys")
def targeted_surveys(team):
    """Every enabled survey that targets ``team`` (``Survey.targets_team``), as dicts for the
    card template: ``{"survey", "state", "url"}``. ``state`` is ``"not_open"``, ``"open"``,
    ``"closed"`` or ``"answered"``; a survey that is not open yet is shown as plain text."""
    now = timezone.now()
    candidates = Survey.objects.filter(
        tournament_id=team.league.tournament_id, enabled=True
    ).order_by("opens_at")
    surveys = [survey for survey in candidates if survey.targets_team(team)]
    if not surveys:
        return []

    answers = {a.survey_id: a for a in SurveyAnswer.objects.filter(team=team, survey__in=surveys)}
    cards = []
    for survey in surveys:
        answer = answers.get(survey.pk)
        if now < survey.opens_at:
            state = "not_open"
        elif answer is not None and answer.submitted_at:
            state = "answered"
        elif now > survey.deadline:
            state = "closed"
        else:
            state = "open"
        url = reverse(
            "portal:survey",
            kwargs={
                "slug": team.league.tournament.slug,
                "team_pk": team.pk,
                "survey_pk": survey.pk,
            },
        )
        cards.append({"survey": survey, "state": state, "url": url})
    return cards
