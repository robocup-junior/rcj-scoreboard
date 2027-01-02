"""The Volunteer applications page: its tabs, the decision with its role picker."""

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.models import RoleAssignment
from core.people.models import Person
from core.people.service import referee_role
from core.tests.factories import (
    RoleFactory,
    UserFactory,
    make_applicant,
)
from core.tests.volunteer_form_helpers import TICK, sent
from tests.helpers import (
    decide_data,
    make_caller,
)

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, person, **data):
    url = _url("application_decide", person.tournament, pk=person.pk)
    return client.post(url, decide_data(person, **data))


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def test_approve_assigns_picked_roles_in_one_step(host_client, host, tournament):
    helper = RoleFactory(tournament=tournament, name="Helper")
    referee = referee_role(tournament)
    person = make_applicant(
        tournament=tournament, user=UserFactory(email="grace@example.test"), first_name="Grace"
    )
    person.preferred_roles = [
        {"rank": 1, "role_name": "Helper", "league": None},
        {"rank": 2, "role_name": "Volunteer", "league": None},
    ]
    person.save(update_fields=["preferred_roles"])

    page = host_client.get(_url("applications", tournament))
    [row] = page.context["people"]
    assert row.pk == person.pk
    html = page.content.decode()
    # An approver's dialog picks the group; the roles come later, or with a posted picker.
    assert 'name="group"' in html and 'name="roles"' not in html
    assert f'data-open-dialog="accept-{person.pk}"' in html and f'id="accept-{person.pk}"' in html

    response = _decide(
        host_client, person, decision="approve", roles=[helper.pk, referee.pk], roles_shown="1"
    )
    assert response.status_code == 302
    person.refresh_from_db()
    assert (person.status, person.decided_by) == ("approved", host)
    assert person.decided_at is not None
    assert set(RoleAssignment.objects.filter(person=person).values_list("role", flat=True)) == {
        helper.pk,
        referee.pk,
    }
    to_them = [m for m in mail.outbox if m.to == ["grace@example.test"]]
    # One mail: it welcomes them and names the roles picked with the approval.
    [grant] = to_them
    assert "Helper" in grant.body and referee.name in grant.body
    accepted = host_client.get(_url("applications_approved", tournament))
    assert f"Accepted by {host.email}," in accepted.content.decode()


# -- moved from test_volunteer_nonref_approval.py: approving a volunteer who unticked refereeing
# must not claim or require a referee seat.


@pytest.fixture
def approve(public_tournament):
    """``action(referee)``: a new volunteer applies (offering to referee or not) and the host
    accepts them; returns their client, their person row and the form's path."""
    cache.clear()
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    host = Client()
    host.force_login(make_caller("host", public_tournament))
    path = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})

    def action(referee=False):
        requester = Client()
        user = UserFactory()
        requester.force_login(user)
        # A wish of the referee role is the offer to referee.
        wish = referee_role(public_tournament) if referee else runner
        data = sent(wish, application_note="Happy to help")
        assert requester.post(path, data).status_code == 302
        request = Person.objects.get(tournament=public_tournament, user=user)
        assert request.offers_to_referee is referee
        decision = reverse(
            "tournament:application_decide",
            kwargs={"slug": public_tournament.slug, "pk": request.pk},
        )
        role = referee_role(public_tournament) if referee else runner
        body = decide_data(request, "approve", roles_shown="1", roles=[role.pk])
        assert host.post(decision, body).status_code == 302
        request.refresh_from_db()
        assert request.status == "approved"
        assert public_tournament.people.filter(user=user).exists()
        assert public_tournament.referees.filter(person__user=user).exists() is referee
        return requester, request, path

    yield action
    cache.clear()


def approval_mail(request):
    (message,) = [
        row
        for row in mail.outbox
        if row.to == [request.user.email] and row.subject.startswith("Welcome to")
    ]
    return message


def test_a_missing_application_is_refused_like_one_the_caller_does_not_decide(
    tournament, league, host_client, client_for
):
    """Only the organizers, who decide every application, are told a number is unused. A
    committee of another sport sees the application lists too, and gets the same 403 for an
    unused number as for the soccer applicant it does not decide."""
    pending = make_applicant(tournament=tournament, leagues=[league])  # a soccer league
    committee = client_for("rescue.committee")
    missing = Person.objects.order_by("-pk").first().pk + 1
    for name in ("application_decide", "application_comment", "application_rejection"):
        here = committee.post(_url(name, tournament, pk=pending.pk))
        nowhere = committee.post(_url(name, tournament, pk=missing))
        assert (here.status_code, nowhere.status_code) == (403, 403), name
        assert host_client.post(_url(name, tournament, pk=missing)).status_code == 404, name


# -- ranked role picker, language list, Settings tab ------------------------------------


def test_the_list_shows_the_preferred_leagues_and_the_application_the_ranked_roles(
    host_client, public_tournament
):
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    judge = RoleFactory(tournament=public_tournament, name="Judge")
    applicant = UserFactory()
    response = _client(applicant).post(
        reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug}),
        {
            "first_name": "Rana",
            "last_name": "Ranked",
            **TICK,
            # Ranked: Judge first, then the referee role, then Runner.
            f"wish_roles_{runner.pk}": "3",
            f"wish_roles_{judge.pk}": "1",
            f"wish_roles_{referee_role(public_tournament).pk}": "2",
            "languages": ["en", "de"],
        },
    )
    assert response.status_code == 302
    person = Person.objects.get(user=applicant)
    assert [wish["role_name"] for wish in person.preferred_roles] == ["Judge", "Referee", "Runner"]
    assert person.languages == "de, en"  # codes, in one fixed order
    row = host_client.get(_url("applications", public_tournament)).content.decode()
    row = row.split('data-label="Preferred league"', 1)[1].split("data-full-application")[0]
    # The list names the leagues, best first: Judge and Runner are general roles here.
    assert row.index("General Volunteers") < row.index("Soccer")
    assert "Judge" not in row
    page = host_client.get(_url("person_edit", public_tournament, pk=person.pk)).content.decode()
    wishes = page.split("person-wishes", 1)[1]
    assert wishes.index("Judge") < wishes.index("Referee") < wishes.index("Runner")
