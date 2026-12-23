"""OnStage staff roles: the committee holds the documents capabilities in OnStage leagues only."""

import pytest

from core.roles import REVIEWER_ROLES, ROLES, SPORTS_ORDERED, Cap, Sport
from core.scopes import StaffSnapshot
from core.tests.factories import LeagueFactory
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def facet_onstage_committee_holds_docs_configure_in_onstage_league_only():
    snapshot = StaffSnapshot(grants=frozenset({"onstage.committee"}))
    onstage = LeagueFactory(league_type="onstage")
    for other in ("rescue", "soccer"):
        assert Cap.DOCS_CONFIGURE not in snapshot.caps(LeagueFactory(league_type=other))
    assert Cap.DOCS_CONFIGURE in snapshot.caps(onstage)
    assert Cap.TEAM_RESOURCES in snapshot.caps(onstage)


def facet_onstage_committee_holds_no_other_sports_or_host_capabilities():
    caps = ROLES["onstage.committee"].caps
    assert not any(c.value.startswith(("soccer.", "rescue.", "tournament.")) for c in caps)


def facet_onstage_roles_are_registered_and_listed():
    assert ROLES["onstage.committee"].committee
    assert ROLES["onstage.judge"].caps == frozenset()
    assert ROLES["onstage.reviewer"].caps == frozenset({Cap.DOCS_REVIEW})
    assert REVIEWER_ROLES[Sport.ONSTAGE] == "onstage.reviewer"
    assert set(SPORTS_ORDERED) == set(Sport)
    assert ROLES["onstage.committee"].display_label == "OnStage committee"
    assert ROLES["onstage.reviewer"].display_label == "OnStage: Document reviewer"


def test_the_onstage_roles_hold_their_capabilities():
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_onstage_committee_holds_docs_configure_in_onstage_league_only,
        facet_onstage_committee_holds_no_other_sports_or_host_capabilities,
        facet_onstage_roles_are_registered_and_listed,
    )
