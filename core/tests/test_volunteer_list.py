"""``/volunteer/``, the badge on Home and where the site opens for a volunteer."""

import datetime

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.people.accommodation_models import AccommodationRequest
from core.people.checklist import checklist
from core.people.models import Person
from core.tests.factories import (
    PersonFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
    make_rescue_league,
)
from core.web.landing import landing_url, post_login_url
from soccer.tests.factories import RefereeFactory
from tests.helpers import get_home, give_permission

pytestmark = pytest.mark.django_db

LIST_URL = reverse("core:volunteer_list")
TODAY = datetime.date.today()


def _days(start, end=None):
    return {
        "start_date": TODAY + datetime.timedelta(days=start),
        "end_date": TODAY + datetime.timedelta(days=start if end is None else end),
    }


def _page(tournament):
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def _open(name, **fields):
    fields = {**_days(30, 32), "accept_volunteer_requests": True, "is_public": True, **fields}
    return TournamentFactory(name=name, **fields)


def _list(client):
    """The page, and a function that cuts out the row of one tournament."""
    html = client.get(LIST_URL).content.decode()

    def row(tournament):
        marker = f'data-tournament="{tournament.slug}"'
        return html.split(marker)[1].split("data-tournament=")[0].split("</section>")[0]

    return html, row


def test_the_list_shows_each_tournament_that_is_not_over_and_how_to_apply(client, settings):
    settings.SLOT_MANAGER_URL = ""
    plain = _open("Plain Cup")
    until = _open("Dated Cup", volunteer_applications_close_on=TODAY + datetime.timedelta(days=5))
    late = _open("Late Cup", volunteer_applications_close_on=TODAY - datetime.timedelta(days=5))
    closed = _open("Closed Cup", accept_volunteer_requests=False)
    running = _open("Running Cup", **_days(-1, 1))
    slots = _open("Slot Cup", people_source="slot_manager")
    _open("Old Cup", **_days(-9, -7))
    _open("Stored Cup", is_archived=True)
    _open("Secret Cup", is_public=False)

    html, row = _list(client)
    for tournament in (plain, until, late, running):
        assert f'href="{_page(tournament)}"' in row(tournament), tournament.name
    assert "Applications open until" in row(until) and until.timezone in row(until)
    assert "marked as late" in row(late) and late.timezone in row(late)
    assert "Applications" not in row(plain)
    for tournament in (closed, slots):  # the slot manager has no address yet
        assert "Ask your organizers personally" in row(tournament), tournament.name
        assert "<a" not in row(tournament), tournament.name
    for name in ("Old Cup", "Stored Cup", "Secret Cup"):
        assert name not in html

    settings.SLOT_MANAGER_URL = "https://slots.example.org/"
    assert f'href="{_page(slots)}"' in _list(client)[1](slots)


def test_an_applicant_sees_their_state_instead_of_apply(client):
    user = UserFactory()
    waiting, accepted, declined = _open("Wait Cup"), _open("Yes Cup"), _open("No Cup")
    private = _open("Private Cup", is_public=False)
    added, hosted = _open("Added Cup", is_public=False), _open("Hosted Cup")
    PersonFactory(tournament=added, user=user, email=user.email)
    TournamentMembership.objects.create(user=user, tournament=hosted, role="host")
    make_applicant(tournament=waiting, user=user)
    make_applicant(tournament=private, user=user)
    make_applicant(tournament=declined, user=user, status=Person.Status.DECLINED)
    make_applicant(tournament=accepted, user=user, status=Person.Status.APPROVED)
    give_permission(user, accepted, "rescue.judge")
    client.force_login(user)
    _html, row = _list(client)
    assert "Waiting for a decision" in row(waiting)
    assert "Waiting for a decision" in row(private)
    assert "Accepted as" in row(accepted)
    # The volunteer page takes no application from these.
    assert "Accepted" in row(added) and f'href="{_page(added)}"' in row(added)
    assert "was not accepted" in row(declined)
    assert "already have a role" in row(hosted)
    gone = Person.objects.get(tournament=waiting, user=user)
    gone.status = Person.Status.WITHDRAWN
    gone.save()
    assert "Withdrawn" in _list(client)[1](waiting)
    html = client.get(_dashboard(waiting)).content.decode()
    assert "Your application: Withdrawn" in html
    for tournament in (waiting, accepted, declined, hosted):
        assert ">Apply<" not in row(tournament)


def test_the_old_join_page_leads_to_the_list_with_its_code(client):
    assert client.get(reverse("core:join"))["Location"] == f"{LIST_URL}#join"
    old = client.get(reverse("core:join"), {"code": "nope"})["Location"]
    assert old == f"{LIST_URL}?code=nope#join"


def test_the_site_opens_on_the_one_application_and_on_home_with_more():
    user = UserFactory()
    first = _open("First Cup")
    # None of these is current.
    make_applicant(tournament=_open("Over Cup", **_days(-9, -7)), user=user)
    make_applicant(tournament=_open("Stored Cup", is_archived=True), user=user)
    make_applicant(tournament=_open("No Cup"), user=user, status=Person.Status.DECLINED)
    make_applicant(tournament=first, user=user)
    PersonFactory(tournament=_open("Past Cup", **_days(-9, -7)), user=user, email=user.email)
    # Nor do an organizer's roles in tournaments that are over.
    for name, fields in (("Hosted Cup", _days(-9, -7)), ("Old Hosted Cup", {"is_archived": True})):
        TournamentMembership.objects.create(
            user=user, tournament=_open(name, **fields), role="host"
        )
    give_permission(user, _open("Committee Cup", **_days(-9, -7)), "rescue.committee")
    assert post_login_url(user) == landing_url(user) == _page(first)

    # A team in the same tournament is a second thing.
    team = TeamFactory(league=make_rescue_league(first))
    contact = team.contacts.create(email=user.email, kind="mentor")
    assert landing_url(user) is None
    contact.delete()
    # So is any link to another tournament, also one that runs today.
    running = _open("Running Cup", **_days(-1, 1))
    added = PersonFactory(tournament=running, user=user, email=user.email)
    assert landing_url(user) is None
    added.delete()
    make_applicant(tournament=_open("Second Cup"), user=user, status=Person.Status.APPROVED)
    assert landing_url(user) is None


@pytest.mark.parametrize("role", ["host", "committee", "judge", "added by hand"])
def test_an_organizer_role_opens_the_tournament_and_a_volunteer_role_does_not(role):
    user, tournament = UserFactory(), _open("Cup")
    if role == "added by hand":
        PersonFactory(tournament=tournament, user=user, email=user.email)
    else:
        make_applicant(tournament=tournament, user=user, status=Person.Status.APPROVED)
    if role == "host":
        TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    elif role == "committee":
        give_permission(user, tournament, "rescue.committee")
    elif role == "judge":
        give_permission(user, tournament, "rescue.judge")
    page = _page if role == "judge" else _dashboard
    assert landing_url(user) == page(tournament)


def test_the_badge_counts_what_is_left_to_do(client):
    user, tournament = UserFactory(), _open("Cup")
    other = _open("Other Cup")
    person = make_applicant(tournament=tournament, user=user, status=Person.Status.APPROVED)
    client.force_login(user)

    def badge():
        html = get_home(client).content.decode()
        assert html.count("t-card-badge") == 1
        part = html.split("t-card-badge")[1].split("</a>")[0]
        assert f'href="{_page(tournament)}"' in part
        return part

    before = badge()
    assert "to do" in before and "Nothing to do" not in before
    assert other.name in get_home(client).content.decode()
    person.tshirt_size = "m"
    person.save()
    after = badge()
    assert after != before
    # A bed is a choice until they asked for one; then its proof of travel is missing.
    tournament.accommodation_enabled = True
    tournament.save()
    assert badge() == after
    bed = AccommodationRequest.objects.create(person=person)
    assert badge() != after
    bed.proof_link = "https://example.test/ticket"
    bed.save()
    assert badge() == after
    bed.state = AccommodationRequest.State.REWORK
    bed.save()
    assert badge() != after


@pytest.mark.parametrize("applied", [True, False], ids=["applied", "added by hand"])
def test_the_tournament_page_says_that_someone_is_accepted_and_as_what(client, applied):
    user, tournament = UserFactory(), _open("Cup")
    assert "data-my-application" not in client.get(_dashboard(tournament)).content.decode()
    client.force_login(user)
    if applied:
        person = make_applicant(tournament=tournament, user=user)
        html = client.get(_dashboard(tournament)).content.decode()
        assert "Your application: Waiting for a decision" in html
        person.status = Person.Status.APPROVED
        person.save()
    else:
        PersonFactory(tournament=tournament, user=user, email=user.email)
    give_permission(user, tournament, "rescue.judge")
    html = client.get(_dashboard(tournament)).content.decode()
    line = html.split("data-my-application")[1].split("</a>")[0]
    assert "You volunteer here: Accepted as" in line
    assert f'href="{_page(tournament)}" data-my-application' in html


@pytest.mark.parametrize(
    ("open_", "referee", "source", "state"),
    [
        (True, False, "standalone", "todo"),
        (False, False, "standalone", "missing"),
        (False, True, "standalone", "todo"),
        (True, True, "slot_manager", "missing"),
    ],
)
def test_the_size_is_a_thing_to_do_only_while_the_form_can_be_sent(open_, referee, source, state):
    tournament = _open("Cup")
    tournament.tshirts_enabled, tournament.accept_volunteer_requests = True, open_
    tournament.people_source = source
    tournament.save()
    person = make_applicant(tournament=tournament, status="approved", tshirt_size="", referee=False)
    if referee:
        RefereeFactory(tournament=tournament, person=person)
    rows = {row["step"].key: row["state"] for row in checklist(tournament, person.user)}
    assert rows["tshirt"] == state


@pytest.mark.parametrize(("status", "shown"), [("applied", True), ("approved", False)])
def test_once_a_tournament_is_over_only_a_waiting_application_is_shown(client, status, shown):
    person = make_applicant(tournament=_open("Cup"), status=status)
    person.tournament.is_archived = True
    person.tournament.save()
    client.force_login(person.user)
    page = client.get(_dashboard(person.tournament)).content.decode()
    assert ("data-my-application" in page) == shown
