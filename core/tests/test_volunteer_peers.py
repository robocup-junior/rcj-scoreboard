"""Approved volunteers (VOL-1 b, CONCEPT3-2 a, VOL-9 a)."""

import pytest
from django.urls import reverse

from core.people.peers import peer_rows, viewer_columns
from core.tests.facet_runner import run_facets
from core.tests.factories import (
    PersonFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from tests.helpers import give_permission, held_keys, permission_assignments

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=True)


def _volunteer(tournament, *roles, granted_by=None):
    user = UserFactory()
    PersonFactory(tournament=tournament, user=user)
    for role in roles:
        give_permission(user, tournament, role, by=granted_by)
    return user


def _url(tournament):
    return reverse("tournament:people_peer_roles", kwargs={"slug": tournament.slug})


def _post(client, tournament, person, roles, shown=("soccer.inspector",)):
    return client.post(
        _url(tournament),
        {"user": person.pk, "roles": list(roles), "roles_shown": list(shown)},
        headers={"X-Requested-With": "fetch"},
    )


def facet_a_volunteer_sees_everyone_with_columns_for_only_their_roles(client, tournament):
    me = _volunteer(tournament, "soccer.inspector")
    other = _volunteer(tournament, "soccer.inspector", "rescue.judge")
    client.force_login(me)
    html = client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Approved volunteers" in html and other.email in html
    assert [r.key for r in viewer_columns(me, tournament)] == ["soccer.inspector"]
    assert "Soccer: Robot inspector" in html
    assert "rescue.judge" not in html.split("data-approved-table")[1].split("</thead>")[0]


def facet_giving_a_role_you_hold_works(client, tournament):
    me = _volunteer(tournament, "soccer.inspector")
    other = _volunteer(tournament, "rescue.judge")
    client.force_login(me)
    response = _post(client, tournament, other, ["soccer.inspector"])
    assert response.status_code == 200 and response.json()["ok"]
    grant = permission_assignments(tournament, other, "soccer.inspector").get()
    assert grant.granted_by == me


def facet_a_role_you_do_not_hold_is_not_given(client, tournament):
    me = _volunteer(tournament, "soccer.inspector")
    other = _volunteer(tournament, "soccer.inspector")
    client.force_login(me)
    _post(
        client,
        tournament,
        other,
        ["soccer.inspector", "rescue.judge"],
        shown=("soccer.inspector", "rescue.judge"),
    )
    assert "rescue.judge" not in held_keys(tournament, other)


def facet_you_may_take_back_only_what_you_gave_or_your_own(client, tournament):
    me = _volunteer(tournament, "soccer.inspector")
    stranger = _volunteer(tournament)
    mine = _volunteer(tournament, "soccer.inspector", granted_by=me)
    theirs = _volunteer(tournament, "soccer.inspector", granted_by=stranger)
    client.force_login(me)
    assert _post(client, tournament, theirs, []).status_code == 403
    assert "soccer.inspector" in held_keys(tournament, theirs)
    assert _post(client, tournament, mine, []).status_code == 200
    assert "soccer.inspector" not in held_keys(tournament, mine)
    # My own role: I may take it away from myself.
    assert _post(client, tournament, me, []).status_code == 200
    assert not held_keys(tournament, me)


def facet_the_panel_greys_out_roles_you_cannot_take_back(client, tournament):
    me = _volunteer(tournament, "soccer.inspector")
    stranger = _volunteer(tournament)
    theirs = _volunteer(tournament, "soccer.inspector", granted_by=stranger)
    client.force_login(me)
    rows = {r["user"].pk: r for r in peer_rows(me, tournament)}
    assert rows[theirs.pk]["cells"][0]["locked"] is True
    assert rows[me.pk]["cells"][0]["locked"] is False


def facet_nobody_else_may_use_it(client, tournament):
    tournament.volunteers_may_decide_requests = False
    tournament.save()
    me = _volunteer(tournament, "soccer.inspector")
    other = _volunteer(tournament, "soccer.inspector")
    client.force_login(me)
    assert _post(client, tournament, other, []).status_code == 403
    assert held_keys(tournament, other)
    outsider = UserFactory()
    client.force_login(outsider)
    assert _post(client, tournament, other, []).status_code in (403, 404)


def facet_hosts_keep_the_grid_and_get_no_second_panel(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    _volunteer(tournament, "soccer.inspector")
    client.force_login(host)
    html = client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "data-approved-table" not in html


def facet_a_renamed_built_in_role_goes_by_its_name_on_the_panel_and_the_chip(client, tournament):
    from core.people.service import permission_role

    me = _volunteer(tournament, "soccer.inspector")
    _volunteer(tournament, "soccer.inspector")
    keeper = permission_role(tournament, "soccer.inspector")
    keeper.name = "Score desk"
    keeper.save(update_fields=["name"])
    client.force_login(me)
    response = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    html = response.content.decode()
    head = html.split("data-approved-table")[1].split("</thead>")[0]
    assert ">Score desk</th>" in head
    assert 'data-role-label="Score desk"' in html
    assert response.context["role_label"] == "Score desk"


def test_approved_volunteers_give_and_take_back_roles_they_hold(client, tournament):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_volunteer_sees_everyone_with_columns_for_only_their_roles,
        facet_giving_a_role_you_hold_works,
        facet_a_role_you_do_not_hold_is_not_given,
        facet_you_may_take_back_only_what_you_gave_or_your_own,
        facet_the_panel_greys_out_roles_you_cannot_take_back,
        facet_nobody_else_may_use_it,
        facet_hosts_keep_the_grid_and_get_no_second_panel,
        facet_a_renamed_built_in_role_goes_by_its_name_on_the_panel_and_the_chip,
    )
