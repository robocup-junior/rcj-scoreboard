"""Approved volunteers (VOL-1 b, CONCEPT3-2 a, VOL-9 a)."""

import pytest
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import (
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.tests.factories import VolunteerFactory
from core.volunteer_peers import may_manage_peers, peer_rows, viewer_columns

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=True)


def _volunteer(tournament, *roles, granted_by=None):
    user = UserFactory()
    VolunteerFactory(tournament=tournament, user=user)
    for role in roles:
        StaffGrant.objects.create(
            user=user, tournament=tournament, role=role, granted_by=granted_by
        )
    return user


def _url(tournament):
    return reverse("tournament:volunteer_peer_roles", kwargs={"slug": tournament.slug})


def _post(client, tournament, person, roles, shown=("soccer.scorekeeper",)):
    return client.post(
        _url(tournament),
        {"user": person.pk, "roles": list(roles), "roles_shown": list(shown)},
        headers={"X-Requested-With": "fetch"},
    )


def test_a_volunteer_sees_everyone_with_columns_for_only_their_roles(client, tournament):
    me = _volunteer(tournament, "soccer.scorekeeper")
    other = _volunteer(tournament, "soccer.scorekeeper", "rescue.judge")
    client.force_login(me)
    html = client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Approved volunteers" in html and other.email in html
    assert [r.key for r in viewer_columns(me, tournament)] == ["soccer.scorekeeper"]
    assert "Soccer: Scorekeeper" in html or "Scorekeeper" in html
    assert "rescue.judge" not in html.split("data-approved-table")[1].split("</thead>")[0]


def test_giving_a_role_you_hold_works(client, tournament):
    me = _volunteer(tournament, "soccer.scorekeeper")
    other = _volunteer(tournament, "rescue.judge")
    client.force_login(me)
    response = _post(client, tournament, other, ["soccer.scorekeeper"])
    assert response.status_code == 200 and response.json()["ok"]
    grant = StaffGrant.objects.get(user=other, role="soccer.scorekeeper")
    assert grant.granted_by == me


def test_a_role_you_do_not_hold_is_not_given(client, tournament):
    me = _volunteer(tournament, "soccer.scorekeeper")
    other = _volunteer(tournament, "soccer.scorekeeper")
    client.force_login(me)
    _post(
        client,
        tournament,
        other,
        ["soccer.scorekeeper", "rescue.judge"],
        shown=("soccer.scorekeeper", "rescue.judge"),
    )
    assert not StaffGrant.objects.filter(user=other, role="rescue.judge").exists()


def test_you_may_take_back_only_what_you_gave_or_your_own(client, tournament):
    me = _volunteer(tournament, "soccer.scorekeeper")
    stranger = _volunteer(tournament)
    mine = _volunteer(tournament, "soccer.scorekeeper", granted_by=me)
    theirs = _volunteer(tournament, "soccer.scorekeeper", granted_by=stranger)
    client.force_login(me)
    assert _post(client, tournament, theirs, []).status_code == 403
    assert StaffGrant.objects.filter(user=theirs, role="soccer.scorekeeper").exists()
    assert _post(client, tournament, mine, []).status_code == 200
    assert not StaffGrant.objects.filter(user=mine, role="soccer.scorekeeper").exists()
    # My own role: I may take it away from myself.
    assert _post(client, tournament, me, []).status_code == 200
    assert not StaffGrant.objects.filter(user=me).exists()


def test_the_panel_greys_out_roles_you_cannot_take_back(client, tournament):
    me = _volunteer(tournament, "soccer.scorekeeper")
    stranger = _volunteer(tournament)
    theirs = _volunteer(tournament, "soccer.scorekeeper", granted_by=stranger)
    client.force_login(me)
    rows = {r["user"].pk: r for r in peer_rows(me, tournament)}
    assert rows[theirs.pk]["cells"][0]["locked"] is True
    assert rows[me.pk]["cells"][0]["locked"] is False


def test_nobody_else_may_use_it(client, tournament):
    tournament.volunteers_may_decide_requests = False
    tournament.referees_may_decide_requests = False
    tournament.save()
    me = _volunteer(tournament, "soccer.scorekeeper")
    other = _volunteer(tournament, "soccer.scorekeeper")
    client.force_login(me)
    assert _post(client, tournament, other, []).status_code == 403
    assert StaffGrant.objects.filter(user=other).exists()
    outsider = UserFactory()
    client.force_login(outsider)
    assert _post(client, tournament, other, []).status_code in (403, 404)


def test_hosts_keep_the_grid_and_get_no_second_panel(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    _volunteer(tournament, "soccer.scorekeeper")
    client.force_login(host)
    html = client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "data-approved-table" not in html
