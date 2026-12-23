"""Where the join links show besides their own page: a line on Referees, and the "Invite
people" card on the tournament dashboard."""

import pytest
from django.test import Client
from django.urls import reverse

from core.models import JoinLink
from core.people.models import Role
from core.people.service import referee_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    UserFactory,
)
from soccer.tests.factories import RefereeFactory
from tests.helpers import switch_off_join_links

pytestmark = pytest.mark.django_db

QR_MARKER = 'class="join-qr-svg"'


def _dashboard(client, tournament):
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    return client.get(url).content.decode()


def _volunteer(client, tournament, *, sport_role, status="approved"):
    """A volunteer with no staff permission: with a role of a sport (the kind that decides
    applications when the host allows it) or with a general role only."""
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, status=status)
    league = None
    if sport_role:
        league = tournament.leagues.filter(abbrev="VQ").first() or LeagueFactory(
            tournament=tournament, abbrev="VQ"
        )
    RoleAssignmentFactory(
        person=person,
        role=RoleFactory(tournament=tournament, league=league, name=f"Helper {user.pk}"),
    )
    client.force_login(user)
    return client


def test_only_hosts_see_a_line_on_referees_and_it_is_no_second_editor(
    client_for, public_tournament, code
):
    """Join links are edited on the People Join links page only; Referees has a line to it."""
    url = reverse("tournament:referee_list", kwargs={"slug": public_tournament.slug})
    join_links_url = reverse("tournament:join_links", kwargs={"slug": public_tournament.slug})
    line = f'<a href="{join_links_url}">People \u203a Join links</a>'
    html = client_for("host").get(url).content.decode()
    assert line in " ".join(html.split())
    assert QR_MARKER not in html and code not in html
    assert 'value="create"' not in html and 'name="label"' not in html
    assert "data-copy-target" not in html
    scorer = client_for("scorer").get(url).content.decode()
    assert line not in " ".join(scorer.split())


def test_the_invite_people_card_shows_each_live_link_to_those_who_can_hand_it_out(
    client_for, public_tournament, code
):
    """The "Invite people" card: each live join link as a QR code with the link and Copy, shown to
    those who can hand it out while the host shows the links to members. Organizers see every
    link. The rest see the links whose roles all belong to their sports, and links with no sport;
    a link mixing sports needs every one of them."""
    LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
    soccer = referee_role(public_tournament)
    rescue = Role.objects.create(tournament=public_tournament, name="Maze", sport="rescue")
    general = Role.objects.create(tournament=public_tournament, name="Desk")
    links = {
        "soccer": JoinLink.create_for(public_tournament, label="Soccer", roles=[soccer]),
        "rescue": JoinLink.create_for(public_tournament, label="Rescue", roles=[rescue]),
        "general": JoinLink.create_for(public_tournament, label="General", roles=[general]),
        "bare": JoinLink.create_for(public_tournament, label="Bare"),
        "soccer+general": JoinLink.create_for(
            public_tournament, label="SoccerPlus", roles=[soccer, general]
        ),
        "mixed": JoinLink.create_for(public_tournament, label="Mixed", roles=[soccer, rescue]),
    }
    gone = JoinLink.create_for(public_tournament, label="Switched off")
    gone.active = False
    gone.save()

    def seen(role):
        html = _dashboard(client_for(role), public_tournament)
        assert ("Invite people" in html) is (role != "viewer"), role
        return {name for name, link in links.items() if link.code in html}

    assert seen("host") == set(links)
    assert seen("referee") == {"soccer", "general", "bare", "soccer+general"}
    assert seen("reviewer_row") == {"rescue", "general", "bare"}
    # The results desk holds Soccer and Rescue: the mixed link too.
    assert seen("scorer") == set(links)
    assert seen("viewer") == set()
    # One block per live link, with QR, link and Copy, and nothing else.
    html = _dashboard(client_for("host"), public_tournament)
    card = html.split('id="invite"', 1)[1].split("</details>", 1)[0]
    assert card.count(QR_MARKER) == len(links) + 1  # the fixture's link and the others
    assert "Soccer" in card and "Switched off" not in card
    assert links["bare"].code in card and code in card  # the link is in the field below its QR
    assert card.count(" hidden>Copy</button>") == len(links) + 1  # the script shows Copy
    assert html.count("js/copy_link.js") == 1
    assert "Or enter the code" not in card and "Roles" not in card
    # Hidden: with the setting off, when archived, and with joining switched off.
    referee = client_for("referee")
    hidden = {}
    public_tournament.show_join_link_to_members = False
    public_tournament.save()
    hidden["setting_off"] = _dashboard(referee, public_tournament)
    public_tournament.show_join_link_to_members = True
    public_tournament.is_archived = True
    public_tournament.save()
    hidden["archived"] = _dashboard(referee, public_tournament)
    public_tournament.is_archived = False
    public_tournament.save()
    switch_off_join_links(public_tournament)
    hidden["joining_off"] = _dashboard(referee, public_tournament)
    for state, html in hidden.items():
        assert "Invite people" not in html, state
        assert QR_MARKER not in html, state


def test_a_volunteer_who_may_decide_sees_only_their_sports_general_and_bare_links(
    client, public_tournament, code
):
    """The volunteer holds a role of Soccer (their league ``VQ``): they see the Soccer link,
    a link of no sport and a link without roles, never the Rescue link or the mixed one. Pending
    volunteers and referees, and a plain volunteer with no sport role, see no card."""
    public_tournament.volunteers_may_decide_requests = True
    public_tournament.save()
    _volunteer(client, public_tournament, sport_role=True, status="applied")
    assert "Invite people" not in _dashboard(client, public_tournament)
    user = UserFactory()
    RefereeFactory(tournament=public_tournament, person__user=user, person__status="applied")
    client.force_login(user)
    assert "Invite people" not in _dashboard(client, public_tournament)
    plain = Client()
    _volunteer(plain, public_tournament, sport_role=False)
    html = _dashboard(plain, public_tournament)
    assert "Invite people" not in html and code not in html

    _volunteer(client, public_tournament, sport_role=True)
    vq = public_tournament.leagues.get(abbrev="VQ")
    LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
    soccer = RoleFactory(tournament=public_tournament, league=vq, name="Mine")
    rescue = Role.objects.create(tournament=public_tournament, name="Maze", sport="rescue")
    general = Role.objects.create(tournament=public_tournament, name="Desk")
    links = {
        "soccer": JoinLink.create_for(public_tournament, label="Mine", roles=[soccer]),
        "rescue": JoinLink.create_for(public_tournament, label="Other", roles=[rescue]),
        "general": JoinLink.create_for(public_tournament, label="Desk", roles=[general]),
        "bare": JoinLink.create_for(public_tournament, label="Bare"),
        "mixed": JoinLink.create_for(public_tournament, label="Both", roles=[soccer, rescue]),
    }
    html = _dashboard(client, public_tournament)
    assert {name for name, link in links.items() if link.code in html} == {
        "soccer",
        "general",
        "bare",
    }
