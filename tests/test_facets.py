"""The facet helper relies on pytest's private fixture cache to build a function fixture again
inside each facet; this fails if a pytest upgrade changes that."""

import pytest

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
