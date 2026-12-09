"""Deleting a person from Everyone: the referee rule is the one for taking away the last
referee role."""

from core.models import Person
from core.people.service import referee_role
from core.tests.factories import LeagueFactory, PersonFactory, RoleAssignmentFactory
from core.tests.test_people_views import _url


def _delete_url(tournament, person):
    return _url("person_delete", tournament, pk=person.pk)


def _referee_person(tournament):
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(tournament=tournament)
    RoleAssignmentFactory(person=referee.person, role=referee_role(tournament))
    return referee


def test_delete_refuses_a_person_whose_referee_has_a_calendar_seat(host_client, tournament):
    import datetime

    from django.utils import timezone

    from core.team_events.models import TeamEvent, TeamEventReferee

    referee = _referee_person(tournament)
    start = timezone.now()
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interviews",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
    )
    seat = TeamEventReferee.objects.create(teamevent=event, referee=referee)

    url = _delete_url(tournament, referee.person)
    assert "calendar feed link" not in host_client.get(url).content.decode()
    refusal = host_client.post(url).content.decode()
    assert "1 calendar item(s) (Interviews), so they cannot be deleted: take them off" in refusal
    assert "taken away" not in refusal
    assert TeamEventReferee.objects.filter(pk=seat.pk).exists()
    assert Person.objects.filter(pk=referee.person.pk).exists()


def test_delete_refuses_a_person_whose_referee_has_a_match(host_client, tournament):
    from core.tests.retract_helpers import soccer_match

    referee = _referee_person(tournament)
    LeagueFactory(tournament=tournament, league_type="soccer")
    referee.league_eligibilities.create(league=tournament.leagues.first())
    soccer_match(tournament, referee)

    html = host_client.post(_delete_url(tournament, referee.person)).content.decode()

    assert "1 match(es), played or still to play, so they cannot be deleted" in html
    assert Person.objects.filter(pk=referee.person.pk).exists()


def test_delete_names_what_goes_with_a_free_referee(host_client, tournament):
    from soccer.models import Referee

    referee = _referee_person(tournament)
    url = _delete_url(tournament, referee.person)

    assert "calendar feed link" in host_client.get(url).content.decode()
    assert host_client.post(url).status_code == 302
    assert not Person.objects.filter(pk=referee.person.pk).exists()
    assert not Referee.objects.filter(pk=referee.pk).exists()


def test_delete_of_a_person_without_a_referee_is_unchanged(host_client, tournament):
    person = PersonFactory(tournament=tournament)
    url = _delete_url(tournament, person)

    assert "calendar feed link" not in host_client.get(url).content.decode()
    assert host_client.post(url).status_code == 302
    assert not Person.objects.filter(pk=person.pk).exists()


def test_delete_names_the_loss_of_a_referee_without_a_referee_role(host_client, tournament):
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(tournament=tournament)

    html = host_client.get(_delete_url(tournament, referee.person)).content.decode()

    assert "calendar feed link" in html
