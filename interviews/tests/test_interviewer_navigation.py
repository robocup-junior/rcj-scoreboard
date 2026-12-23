"""How an interviewer finds their interviews: the sidebar and the home page's to-do line."""

import pytest
from django.urls import reverse

from core.tests.factories import TeamFactory
from inspection.tests.factories import staff_client
from interviews.models import InterviewAssignment
from tests.helpers import get_home

pytestmark = pytest.mark.django_db


def test_an_interviewer_finds_my_interviews(interviewer_client, interviewer, interview, tournament):
    for name in ("Alpha", "Beta"):
        team = TeamFactory(league=interview.league, name=name)
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=interviewer)
    my = reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})

    dashboard = interviewer_client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()
    _, _, tasks = dashboard.partition("data-my-tasks")
    assert f'href="{my}"' in tasks.partition("</ul>")[0]
    home = get_home(interviewer_client).content.decode()
    assert "You have 2 teams to interview" in home

    # Organizers have no My interviews item.
    staff_client(interviewer_client, tournament, "soccer.committee")
    page = interviewer_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert f'href="{my}"' not in page.content.decode()
