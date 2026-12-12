"""Printed badges use exactly the private roster and role labels visible on the source list."""

from django.urls import reverse

from core.people.service import referee_role
from core.teams.contact_kinds import rename_kind
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
)
from core.views.badges import Badge


def test_team_badges_follow_the_filter_and_the_readers_contact_access(
    client_for, tournament, league
):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue")
    TeamFactory(league=rescue, name="Red Rescue", mentor_name="Private Name")
    TeamFactory(league=league, name="Blue", mentor_name="Other Name")
    team = TeamFactory(league=league, name="Red", members="private@example.test")
    team.contacts.create(name="Ada", kind="mentor", email="ada@example.test")
    team.contacts.create(name="", kind="member", email="member@example.test")

    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    response = client_for("soccer.committee").get(url, {"badges": 1, "q": "Red"})

    assert response.context["badges"] == [
        Badge("", "Member", "Red · IR"),
        Badge("Ada", "Mentor", "Red · IR"),
    ]
    assert b"private@example.test" not in response.content
    assert b"member@example.test" not in response.content
    assert b"Private Name" not in response.content


def test_old_team_without_contacts_gets_a_mentor_or_write_in_badge(host_client, tournament, league):
    rename_kind(tournament.contact_kinds.get(key="mentor"), "Coach")
    TeamFactory(league=league, name="A", mentor_name="Jo")
    TeamFactory(league=league, name="B")

    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    response = host_client.get(url, {"badges": 1})

    assert response.context["badges"] == [
        Badge("Jo", "Coach", "A · IR"),
        Badge("", "Team", "B · IR"),
    ]


def test_filtered_people_badges_use_only_the_sports_visible_roles(client_for, tournament):
    person = PersonFactory(
        tournament=tournament, first_name="Lee", disciplines="soccer,rescue", league_type="soccer"
    )
    referee = referee_role(tournament)
    RoleAssignmentFactory(person=person, role=referee)
    other = RoleFactory(tournament=tournament, sport="rescue", name="Field lead")
    RoleAssignmentFactory(person=person, role=other)
    PersonFactory(tournament=tournament, first_name="Lee", status="applied", league_type="soccer")
    PersonFactory(tournament=tournament, first_name="Lee", league_type="rescue")
    PersonFactory(tournament=tournament, first_name="Alex", league_type="soccer")

    url = reverse("soccer:people", kwargs={"slug": tournament.slug})
    response = client_for("soccer.committee").get(url, {"q": "Lee", "badges": 1})

    assert response.context["badges"] == [Badge(person.full_name, referee.name, "Soccer")]
