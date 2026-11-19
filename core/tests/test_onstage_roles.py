"""OnStage staff roles: the committee holds the documents capabilities in OnStage leagues only."""

import pytest

from core.roles import Cap
from core.scopes import StaffSnapshot
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def test_onstage_committee_holds_docs_configure_in_onstage_league_only():
    snapshot = StaffSnapshot(grants=frozenset({"onstage.committee"}))
    onstage = LeagueFactory(league_type="onstage")
    for other in ("rescue", "soccer"):
        assert Cap.DOCS_CONFIGURE not in snapshot.caps(LeagueFactory(league_type=other))
    assert Cap.DOCS_CONFIGURE in snapshot.caps(onstage)
    assert Cap.TEAM_RESOURCES in snapshot.caps(onstage)
