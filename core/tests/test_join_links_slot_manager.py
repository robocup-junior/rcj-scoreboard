"""A tournament whose people come from the slot manager serves no join links (Ruling BA).

The switch is per tournament and only read where links are served: nothing about a link is
changed when it flips, so switching back to "Entered here" makes the links work as before."""

import pytest
from django.urls import reverse

from core.models import JoinLink, Tournament
from core.people.join_links import ensure_default_join_links
from core.people.service import referee_role
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from core.tests.volunteer_form_helpers import TICK, with_profile
from tests.helpers import roles

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _source(tournament, source):
    tournament.people_source = source
    tournament.save(update_fields=["people_source"])


def _slot_manager(tournament):
    _source(tournament, Tournament.PeopleSource.SLOT_MANAGER)


def _standalone(tournament):
    _source(tournament, Tournament.PeopleSource.STANDALONE)


def _join(code):
    return reverse("core:join_code", args=[code])


def _state(link):
    link.refresh_from_db()
    return (
        link.label,
        link.code,
        link.active,
        link.revoked_at,
        link.auto_approve,
        sorted(link.roles.values_list("pk", flat=True)),
    )


@pytest.fixture
def link(tournament):
    return JoinLink.create_for(
        tournament, label="Inspectors", roles=roles(tournament, "soccer.inspector")
    )


def test_standalone_makes_one_default_link_per_league_slot_manager_makes_none(tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    LeagueFactory(tournament=tournament, league_type="soccer")
    _slot_manager(tournament)
    assert ensure_default_join_links(tournament) == []
    assert not tournament.join_links.exists()
    _standalone(tournament)
    [made] = ensure_default_join_links(tournament)
    assert made.seed_discipline == "soccer"


def test_the_join_links_pages_sidebar_and_members_in_slot_manager_mode(
    host_client, client, tournament, link, settings
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    dashboard = _url("dashboard", tournament)
    referees = _url("referee_list", tournament)
    # Standalone: the links are listed and edited, members are shown the link, and the sidebar and
    # the Referees page point to Join links.
    page = host_client.get(dashboard)
    assert "Join links" in [item["label"] for item in page.context["nav_people"]]
    assert page.context["join_links"]
    assert _url("join_links", tournament) in host_client.get(referees).content.decode()
    html = host_client.get(_url("join_links", tournament)).content.decode()
    assert "data-join-link-list" in html and link.label in html and "Add join link" in html
    host_client.post(
        _url("join_link_action", tournament, pk=link.pk),
        {"action": "save", "label": "Renamed", "roles_shown": "1"},
    )
    link.refresh_from_db()
    assert link.label == "Renamed"

    # Slot manager: only the notice, with a placeholder until the slot manager has an address.
    LeagueFactory(tournament=tournament, league_type="soccer")
    _slot_manager(tournament)
    settings.SLOT_MANAGER_URL = ""
    page = host_client.get(dashboard)
    labels = [item["label"] for item in page.context["nav_people"]]
    assert "Join links" not in labels and "Everyone" in labels
    assert page.context["join_links"] == []
    assert _url("join_links", tournament) not in host_client.get(referees).content.decode()
    html = host_client.get(_url("join_links", tournament)).content.decode()
    assert "slot manager" in html and "(link coming)" in html
    assert "no join links here" in html
    assert "data-join-link-list" not in html and "Add join link" not in html
    assert link.label not in html and "Delete" not in html
    assert tournament.join_links.count() == 1  # opening the page made no default link
    settings.SLOT_MANAGER_URL = "https://slots.example.org/"
    html = host_client.get(_url("join_links", tournament)).content.decode()
    assert 'href="https://slots.example.org/"' in html
    for page in (_url("join_link_new", tournament), _url("join_link_edit", tournament, pk=link.pk)):
        response = host_client.get(page)
        assert response.status_code == 200, page
        html = response.content.decode()
        assert "no join links here" in html and "data-join-link-form" not in html, page
    # A forged post changes nothing.
    before = _state(link)
    response = host_client.post(
        _url("join_link_action", tournament, pk=link.pk),
        {"action": "save", "label": "Hijacked", "auto_approve": "on", "roles_shown": "1"},
    )
    assert response.status_code == 200
    assert _state(link) == before
    response = host_client.post(
        _url("join_link_create", tournament), {"action": "create", "label": "Sneaky"}
    )
    assert response.status_code == 200
    assert tournament.join_links.count() == 1
    # Access is checked before the notice: a private tournament is a 404 to someone not in it.
    client.force_login(UserFactory())
    assert client.get(_url("join_links", tournament)).status_code == 404
    response = client.post(_url("join_link_action", tournament, pk=link.pk), {"action": "delete"})
    assert response.status_code == 404
    assert tournament.join_links.filter(pk=link.pk).exists()


def test_a_code_answers_a_notice_and_adds_nobody_and_the_switch_never_touches_a_link(
    client, tournament, link, settings
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    off = JoinLink.create_for(tournament, label="Off", active=False)
    auto = JoinLink.create_for(
        tournament,
        label="Referees",
        auto_approve=True,
        roles=[referee_role(tournament), *roles(tournament, "soccer.inspector")],
    )
    other = TournamentFactory(is_public=True)
    working = JoinLink.create_for(other, label="Open", roles=roles(other, "soccer.inspector"))
    before = (_state(link), _state(off))
    settings.SLOT_MANAGER_URL = ""
    _slot_manager(tournament)
    # A signed-out caller is told as well.
    response = client.get(_join(link.code))
    assert response.status_code == 200 and b"slot manager" in response.content
    user = UserFactory()
    client.force_login(user)
    response = client.get(_join(link.code))
    assert response.status_code == 200
    html = response.content.decode()
    assert "slot manager" in html and "(link coming)" in html
    assert 'name="first_name"' not in html
    sent = client.post(_join(link.code), {"first_name": "Ada", "last_name": "Lovelace", **TICK})
    assert sent.status_code == 200
    # The code entry page leads to the notice; even a switched-off link answers it.
    response = client.get(reverse("core:join"), {"code": link.code}, follow=True)
    assert response.redirect_chain[-1][0] == _join(link.code)
    assert b"slot manager" in response.content
    response = client.get(_join(off.code))
    assert response.status_code == 200 and b"slot manager" in response.content
    # Auto-approve links add nobody.
    client.post(_join(auto.code), {"first_name": "Ada", "last_name": "Lovelace", **TICK})
    assert not tournament.people.filter(user=user).exists()
    # Only the slot manager tournament is inert.
    with_profile(user)
    page = client.get(_join(working.code))
    assert page.status_code == 200 and b'name="application_note"' in page.content
    client.post(_join(working.code), {"first_name": "Ada", "last_name": "Lovelace", **TICK})
    assert other.people.filter(user=user).exists()
    assert not tournament.people.filter(user=user).exists()

    # Switching back: no link was touched, and standalone works again.
    _standalone(tournament)
    assert (_state(link), _state(off)) == before
    page = client.get(_join(link.code))
    assert page.status_code == 200 and b'name="application_note"' in page.content
    assert client.get(_join(off.code)).status_code == 404  # still off
    client.post(_join(link.code), {"first_name": "Ada", "last_name": "Lovelace", **TICK})
    assert tournament.people.filter(user=user).exists()
