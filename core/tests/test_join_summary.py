"""The Approvals box "What this means right now" (CONCEPT-3, VOL-3, VOL-5)."""

import pytest

from core.models import JoinLink
from core.people.join_summary import SENTENCES, join_summary
from core.tests.factories import TournamentFactory
from tests.helpers import make_international, roles

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=True)


def _at_once(tournament, label="Soccer volunteers"):
    return JoinLink.create_for(
        tournament, label=label, auto_approve=True, roles=roles(tournament, "soccer.inspector")
    )


def test_the_join_summary(tournament):
    """The lines follow the switches and the links."""
    link = _at_once(tournament)

    def lines(*links, **switches):
        shown = {"accept_volunteer_requests": True, "show_join_link_to_members": True}
        for name, value in (shown | {"is_public": True} | switches).items():
            setattr(tournament, name, value)
        return join_summary(tournament, links)["lines"]

    decides, form, at_once, shown = lines(link)
    assert (decides, form) == (SENTENCES["who_decides"], SENTENCES["form_on"])
    assert "Whoever opens Soccer volunteers" in at_once and "Soccer: Robot inspector" in at_once
    assert shown == SENTENCES["shown_on_staff"]
    assert SENTENCES["form_off"] in lines(link, accept_volunteer_requests=False)
    assert SENTENCES["form_private"] in lines(link, is_public=False)
    assert SENTENCES["shown_off"] in lines(link, show_join_link_to_members=False)
    # A link with no roles waits for a decision even when it is set to approve at once.
    bare = JoinLink.create_for(tournament, label="Bare", auto_approve=True)
    assert any("Bare waits for a decision. It has no roles" in line for line in lines(bare))
    link.deactivate()
    assert {SENTENCES["links_none"], SENTENCES["shown_on_no_link"]} <= set(lines(link))


@pytest.mark.parametrize(
    ("international", "switch", "on"),
    [(True, "committees_accept", False), (False, "loc_decides", True)],
    ids=["committee step off", "LOC step on at a standard tournament"],
)
def test_who_decides_follows_the_switches(tournament, international, switch, on):
    if international:
        make_international(tournament)
    setattr(tournament, switch, on)

    decides = join_summary(tournament, [])["lines"][0]

    assert ("league committee" in decides) == tournament.committees_accept
    assert ("LOC" in decides) == tournament.loc_decides


def test_the_summary_says_when_nobody_can_apply_or_join(tournament):
    tournament.accept_volunteer_requests = False
    assert join_summary(tournament, [])["note"] == SENTENCES["note"]
    assert not join_summary(tournament, [_at_once(tournament)])["note"]  # members see the link
