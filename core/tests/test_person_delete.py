"""Deleting a person from Everyone: the referee rule is the one for taking away the last
referee role."""

from core.models import Person
from core.people.service import referee_role
from core.tests.facet_runner import run_facets
from core.tests.factories import RoleAssignmentFactory
from core.tests.people_views_helpers import _url


def _delete_url(tournament, person):
    return _url("person_delete", tournament, pk=person.pk)


def _referee_person(tournament):
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(tournament=tournament)
    RoleAssignmentFactory(person=referee.person, role=referee_role(tournament))
    return referee


def _seat(tournament, referee):
    import datetime

    from django.utils import timezone

    from core.team_events.models import TeamEvent, TeamEventReferee

    start = timezone.now()
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interviews",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
    )
    return TeamEventReferee.objects.create(teamevent=event, referee=referee)


def facet_delete_refuses_a_person_whose_referee_has_a_calendar_seat(host_client, tournament):
    from core.team_events.models import TeamEventReferee

    referee = _referee_person(tournament)
    seat = _seat(tournament, referee)

    url = _delete_url(tournament, referee.person)
    assert "calendar feed link" not in host_client.get(url).content.decode()
    refusal = host_client.post(url).content.decode()
    assert "1 calendar item(s) (Interviews), so they cannot be deleted: take them off" in refusal
    assert "taken away" not in refusal
    assert TeamEventReferee.objects.filter(pk=seat.pk).exists()
    assert Person.objects.filter(pk=referee.person.pk).exists()


def facet_delete_names_the_loss_of_a_referee_without_a_referee_role(host_client, tournament):
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(tournament=tournament)

    html = host_client.get(_delete_url(tournament, referee.person)).content.decode()

    assert "Deleting them deletes" in html and "calendar feed link" in html


def facet_delete_names_the_matches_before_the_seats(host_client, tournament):
    from core.team_events.models import TeamEventReferee
    from core.tests.factories import LeagueFactory
    from core.tests.retract_helpers import soccer_match

    referee = _referee_person(tournament)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    referee.league_eligibilities.create(league=league)
    match = soccer_match(tournament, referee).match
    seat = _seat(tournament, referee)

    refusal = host_client.post(_delete_url(tournament, referee.person)).content.decode()

    assert f"1 match(es), played or still to play ({match}), so they cannot be deleted" in refusal
    assert "can be unassigned first" in refusal and "calendar item(s)" not in refusal
    assert TeamEventReferee.objects.filter(pk=seat.pk).exists()
    assert Person.objects.filter(pk=referee.person.pk).exists()


def test_deleting_a_person_names_what_it_takes_with_it(host_client, tournament, client, host):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_delete_refuses_a_person_whose_referee_has_a_calendar_seat,
        facet_delete_names_the_loss_of_a_referee_without_a_referee_role,
        facet_delete_names_the_matches_before_the_seats,
    )
