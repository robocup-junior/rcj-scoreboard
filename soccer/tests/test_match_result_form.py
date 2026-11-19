import pytest

from soccer.forms import MatchResultForm
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _bound(match, **post):
    data = {
        "version": match.version,
        "status": match.status,
        "home_goals": "",
        "away_goals": "",
        "forfeit_side": "",
        "comment": "",
        **post,
    }
    return MatchResultForm(data, instance=match)


@pytest.mark.parametrize(
    ("post", "error_fields"),
    [({"status": "forfeited", "home_goals": 0, "away_goals": 0}, {"forfeit_side"})],
)
def test_invalid_submissions(match, post, error_fields):
    form = _bound(match, **post)
    assert not form.is_valid()
    assert error_fields <= set(form.errors)
