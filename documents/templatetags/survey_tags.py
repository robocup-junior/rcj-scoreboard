"""Template helper for the team portal home's Survey card grid.

Kept as a template tag rather than inline template ORM traversal (which
would need ``.filter(enabled=True)`` -- Django templates can only call
zero-arg callables via dot lookup) or a change to
``documents.portal.TeamPortalHomeView``'s context (explicitly out of scope,
Documents' and Cabinet's cards both rely on that context staying fixed --
see migration plan Phase 4/5 section D). ``targeted_surveys`` centralises
"which surveys does this team see, and in what state" so
``_portal_survey_card.html`` stays a dumb render loop.
"""

from django import template
from django.urls import reverse
from django.utils import timezone

from documents.models import Survey, SurveyAnswer
from documents.portal import get_or_create_team_profile

register = template.Library()


@register.filter(name="targeted_surveys")
def targeted_surveys(team, portal_token=None):
    """Every enabled Survey visible to ``team`` (leagues/teams targeting,
    or tournament-wide when both are empty -- see
    ``documents.surveys.Survey.targets_team``), as a list of small dicts for
    the card template: ``{"survey", "state", "url"}``.

    ``state`` is one of ``"not_open"`` / ``"open"`` / ``"closed"`` /
    ``"answered"``. The card template renders ``not_open`` surveys as
    plain text (no ``<a>`` at all) -- the clickable link only appears once
    the survey has actually opened, per the migration plan's "fix the
    source's own bug: gate the page render on opens_at too" note.
    """
    now = timezone.now()
    candidates = Survey.objects.filter(
        tournament_id=team.league.tournament_id, enabled=True
    ).order_by("opens_at")
    surveys = [survey for survey in candidates if survey.targets_team(team)]
    if not surveys:
        return []

    profile = get_or_create_team_profile(team)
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
            "rescue:team_survey",
            kwargs={
                "slug": team.league.tournament.slug,
                "team_pk": team.pk,
                "token": portal_token or profile.access_token,
                "survey_pk": survey.pk,
            },
        )
        cards.append({"survey": survey, "state": state, "url": url})
    return cards
