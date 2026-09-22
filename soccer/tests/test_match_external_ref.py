import pytest

from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("kwargs", "stored"),
    [({}, {}), ({"external_ref": {"catigoal": {"number": 7}}}, {"catigoal": {"number": 7}})],
    ids=["default", "round_trip"],
)
def test_match_external_ref(stage, kwargs, stored):
    match = MatchFactory(stage=stage, **kwargs)
    match.refresh_from_db()
    assert match.external_ref == stored
