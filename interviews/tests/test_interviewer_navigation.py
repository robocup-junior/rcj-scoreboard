"""How an interviewer finds their interviews: the sidebar, the page after signing in and the
home page's to-do line."""

import pytest
from django.urls import reverse

from core.landing import post_login_url
from core.tests.factories import TeamFactory
from interviews.models import InterviewAssignment

pytestmark = pytest.mark.django_db


def test_an_interviewer_finds_my_interviews(interviewer_client, interviewer, interview, tournament):
    for name in ("Alpha", "Beta"):
        team = TeamFactory(league=interview.league, name=name)
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=interviewer)
    my = reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})

    page = interviewer_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))

    assert f'href="{my}"' in page.content.decode()
    assert post_login_url(interviewer) == my
    home = interviewer_client.get("/").content.decode()
    assert "You have 2 teams to interview" in home


def test_organizers_have_no_my_interviews_item(organizer_client, tournament):
    my = reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})
    page = organizer_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert f'href="{my}"' not in page.content.decode()
