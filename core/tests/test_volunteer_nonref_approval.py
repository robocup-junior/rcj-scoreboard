"""Approving a volunteer who unticked refereeing must not claim or require a referee seat."""

import re
from urllib.parse import urlsplit

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.models import PendingToast
from core.models_people import Person
from core.tests.factories import LeagueFactory, UserFactory
from documents.models import Reviewer
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def approve(public_tournament):
    cache.clear()
    league = LeagueFactory(tournament=public_tournament)
    requester = Client()
    user = UserFactory()
    requester.force_login(user)
    host = Client()
    host.force_login(make_caller("host", public_tournament))
    path = reverse("tournament:volunteer_request", kwargs={"slug": public_tournament.slug})

    def action(referee=False):
        data = {"first_name": "Grace", "last_name": "Hopper", "note": "Happy to help"}
        if referee:
            data.update(referee="on", leagues=[league.pk])
        assert requester.post(path, data).status_code == 302
        request = Person.objects.get(tournament=public_tournament, user=user)
        assert request.wants_referee is referee
        decision = reverse(
            "tournament:volunteer_request_decide",
            kwargs={"slug": public_tournament.slug, "pk": request.pk},
        )
        assert host.post(decision, {"action": "approve"}).status_code == 302
        request.refresh_from_db()
        assert request.status == "approved"
        assert public_tournament.people.filter(user=user).exists()
        assert public_tournament.referees.filter(user=user).exists() is referee
        return requester, request, path

    yield action
    cache.clear()


@pytest.mark.parametrize("referee", [False, True])
def test_approval_status_does_not_offer_another_request(approve, referee):
    requester, request, path = approve(referee)
    response = requester.get(path)
    assert response.status_code == 200
    assert response.context.get("volunteer_request") == request
    assert b"approved your request" in response.content
    assert b'name="first_name"' not in response.content
    if not referee:
        assert b"You are on the\n            referee list" not in response.content


@pytest.mark.parametrize("referee", [False, True])
def test_approval_mail_names_the_actual_role(approve, referee):
    _requester, request, _path = approve(referee)
    message = approval_mail(request)
    toast = PendingToast.objects.get(recipient=request.user)
    assert (
        toast.text
        == f"You are now a {'referee' if referee else 'volunteer'} at {request.tournament.name}."
    )
    if referee:
        assert "referee" in message.subject.lower()
    else:
        assert "volunteer" in message.subject.lower()
        assert "now on its referee list" not in message.body


def approval_mail(request):
    (message,) = [
        row
        for row in mail.outbox
        if row.to == [request.user.email]
        and "Your request to volunteer" in row.body
        and "was approved" in row.body
    ]
    return message


@pytest.mark.parametrize("referee", [False, True])
def test_approval_mail_destination_is_reachable_for_the_actual_role(approve, referee):
    requester, request, _path = approve(referee)
    message = approval_mail(request)
    links = re.findall(r"https?://[^\s]+", message.body)
    assert links
    for link in links:
        url = urlsplit(link)
        assert url.netloc == "testserver"
        assert (
            requester.get(
                url.path + ("?" + url.query if url.query else ""), follow=True
            ).status_code
            == 200
        )


def test_an_approved_former_referee_can_still_request_after_role_removal(approve):
    requester, request, path = approve(True)
    request.tournament.referees.get(user=request.user).delete()
    response = requester.get(path)
    assert response.status_code == 200
    assert b'name="first_name"' in response.content


@pytest.mark.parametrize("referee", [False, True])
def test_current_approved_member_cannot_create_a_duplicate_request(approve, referee):
    requester, request, path = approve(referee)
    response = requester.post(path, {"first_name": "Again", "last_name": "Again"})
    assert response.status_code == 200
    assert response.context.get("volunteer_request") == request
    assert Person.objects.filter(tournament=request.tournament, user=request.user).count() == 1
    toast = PendingToast.objects.get(recipient=request.user)
    assert toast.delivered_at is not None


def test_an_approved_nonreferee_can_request_after_volunteer_membership_removal(approve):
    requester, request, path = approve(False)
    # Removed as a volunteer: the person goes, and with it the roles approval gave them.
    request.tournament.people.get(user=request.user).delete()
    request.user.staff_grants.filter(tournament=request.tournament).delete()
    Reviewer.objects.filter(user=request.user).delete()
    response = requester.get(path)
    assert response.status_code == 200
    assert b'name="first_name"' in response.content
    assert requester.post(path, {"first_name": "Grace", "last_name": "Hopper"}).status_code == 302
    assert request.tournament.people.filter(user=request.user, status="applied").exists()
