"""P-V1: one default join link per discipline on the Join links page."""

import pytest

from core.models import JoinLink
from core.models.joining import discipline_label
from core.people.join_links import ensure_default_join_links
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.volunteer_form_helpers import TICK
from tests.helpers import change, link_keys, make_caller, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def tournament():
    t = TournamentFactory()
    LeagueFactory(tournament=t, league_type="soccer", abbrev="SE")
    LeagueFactory(tournament=t, league_type="soccer", abbrev="SL")
    LeagueFactory(tournament=t, league_type="rescue", abbrev="RL")
    return t


@pytest.fixture
def host(client, tournament):
    user = make_caller("host", tournament)
    client.force_login(user)
    return user


def test_the_default_links_of_the_join_links_page(client, tournament, host):
    # The first visit creates one link per discipline with a league.
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    html = client.get(url("join_links", tournament)).content.decode()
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
        and url("join_link_edit", tournament, soccer) in html
    )
    # The second visit creates nothing, and a disabled link stays off.
    rescue = links["Rescue volunteers"]
    change(rescue, active=False)
    client.get(url("join_links", tournament))
    assert tournament.join_links.count() == 2
    rescue.refresh_from_db()
    assert rescue.active is False
    # An onstage league gets a link with the onstage roles.
    LeagueFactory(tournament=tournament, league_type="onstage", abbrev="OS")
    html = client.get(url("join_links", tournament)).content.decode()
    link = tournament.join_links.get(label=discipline_label("onstage"))
    assert link_keys(link) == ["onstage.judge", "onstage.reviewer"] and link.auto_approve
    assert link.approves_at_once
    assert "No roles: whoever joins gets nothing to do" not in html
    # Every setting of a default link is editable.
    response = client.post(
        url("join_link_action", tournament, soccer),
        {"action": "save", "label": "Referees only", "roles_shown": "1"},
    )
    assert response.status_code == 302
    soccer.refresh_from_db()
    assert (soccer.label, link_keys(soccer), soccer.auto_approve) == ("Referees only", [], False)
    # The renamed link is not recreated under its old label by hand; the old label is now free.
    assert ensure_default_join_links(tournament)[0].label == "Soccer volunteers"
    # A link with no roles sends a request even with auto-approve.
    plain = JoinLink.create_for(tournament, auto_approve=True)
    joiner = UserFactory()
    client.force_login(joiner)
    client.post(
        url("core:join_code", code=plain.code),
        {
            "first_name": "A",
            "last_name": "B",
            **TICK,
            "leagues": [tournament.leagues.first().pk],
        },
    )
    assert tournament.people.filter(user=joiner, status="applied").exists()
