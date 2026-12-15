"""P-V1: one default join link per discipline on the Join links page."""

import pytest
from django.urls import reverse

from core.models import JoinLink
from core.people.join_links import discipline_label, ensure_default_join_links
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.tests.volunteer_form_helpers import TICK
from tests.helpers import link_keys

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    t = TournamentFactory()
    LeagueFactory(tournament=t, league_type="soccer", abbrev="SE")
    LeagueFactory(tournament=t, league_type="soccer", abbrev="SL")
    LeagueFactory(tournament=t, league_type="rescue", abbrev="RL")
    return t


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _page(tournament):
    return reverse("tournament:join_links", kwargs={"slug": tournament.slug})


def test_first_visit_creates_one_link_per_discipline_with_a_league(client, tournament, host):
    html = client.get(_page(tournament)).content.decode()
    links = {link.label: link for link in tournament.join_links.all()}
    assert set(links) == {"Soccer volunteers", "Rescue volunteers"}
    soccer = links["Soccer volunteers"]
    assert soccer.active and soccer.auto_approve and soccer.approves_at_once
    keys = link_keys(soccer)
    assert keys and all(k.startswith("soccer.") for k in keys)
    assert "soccer.committee" not in keys
    # The referee role is given by hand only: anyone the auto-approve link reaches is no referee.
    assert not soccer.roles.filter(is_referee=True).exists()
    assert (
        "Soccer volunteers" in html
        and "join-qr" in html
        and reverse("tournament:join_link_edit", kwargs={"slug": tournament.slug, "pk": soccer.pk})
        in html
    )


def test_second_visit_creates_nothing_and_a_disabled_link_stays_off(client, tournament, host):
    client.get(_page(tournament))
    link = tournament.join_links.get(label="Rescue volunteers")
    link.active = False
    link.save()
    client.get(_page(tournament))
    assert tournament.join_links.count() == 2
    link.refresh_from_db()
    assert link.active is False


def test_an_onstage_league_gets_a_link_with_the_onstage_roles(client, tournament, host):
    LeagueFactory(tournament=tournament, league_type="onstage", abbrev="OS")
    html = client.get(_page(tournament)).content.decode()
    link = tournament.join_links.get(label=discipline_label("onstage"))
    assert link_keys(link) == ["onstage.judge", "onstage.reviewer"] and link.auto_approve
    assert link.approves_at_once
    assert "No roles: whoever joins gets nothing to do" not in html


def test_every_setting_of_a_default_link_is_editable(client, tournament, host):
    client.get(_page(tournament))
    link = tournament.join_links.get(label="Soccer volunteers")
    response = client.post(
        reverse("tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}),
        {"action": "save", "label": "Referees only", "roles_shown": "1"},
    )
    assert response.status_code == 302
    link.refresh_from_db()
    assert (link.label, link_keys(link), link.auto_approve) == ("Referees only", [], False)
    # The renamed link is not recreated under its old label by hand; the old label is now free.
    assert ensure_default_join_links(tournament)[0].label == "Soccer volunteers"


def test_a_no_roles_link_sends_a_request_even_with_auto_approve(client, tournament):
    link = JoinLink.create_for(tournament, auto_approve=True)
    joiner = UserFactory()
    client.force_login(joiner)
    client.post(
        reverse("core:join_code", args=[link.code]),
        {
            "first_name": "A",
            "last_name": "B",
            **TICK,
            "leagues": [tournament.leagues.first().pk],
        },
    )
    assert tournament.people.filter(user=joiner, status="applied").exists()
