"""The facet helper relies on pytest's private fixture cache to build a function fixture again
inside each facet; this fails if a pytest upgrade changes that."""

import pytest

from core.models import League
from core.tests.factories import LeagueFactory
from soccer.tests.calendar_moves_helpers import undone
from tests.facets import facet

pytestmark = pytest.mark.django_db

BUILT = []


@pytest.fixture
def fresh():
    BUILT.append(1)
    yield len(BUILT)
    BUILT.append(-1)


def test_each_facet_builds_and_tears_down_its_own_fixture(request):
    BUILT.clear()
    with facet(request) as get:
        assert get("fresh") == 1
    assert BUILT == [1, -1]
    with facet(request) as get:
        assert get("fresh") == 3
    assert BUILT == [1, -1, 1, -1]


def test_a_failing_facet_names_itself_in_the_message():
    with pytest.raises(AssertionError, match=r"\[facet second\] nope"), facet("second"):
        raise AssertionError("nope")


def test_an_unlogged_write_fails_before_its_rollback_forgets_it():
    league = LeagueFactory()
    rows = League.objects.filter(pk=league.pk)
    with (
        pytest.raises(AssertionError, match=r"(?s)\[facet bulk\].*update of League"),
        facet("bulk"),
    ):
        rows.update(name="Renamed")
    with pytest.raises(AssertionError, match="update of League"), undone():
        rows.update(name="Renamed")
