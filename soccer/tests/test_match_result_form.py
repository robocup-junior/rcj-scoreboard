import pytest

from soccer.forms import MatchResultForm, _NumericStepperWidget
from soccer.models import Match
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


def test_stepper_widget_attrs():
    attrs = _NumericStepperWidget().build_attrs({})
    assert attrs["inputmode"] == "numeric"
    assert attrs["min"] == "0"
    assert "match-stepper-input" in attrs["class"]


@pytest.mark.parametrize(
    ("post", "error_fields"),
    [
        ({"status": "completed"}, {"home_goals", "away_goals"}),
        ({"status": "forfeited", "home_goals": 0, "away_goals": 0}, {"forfeit_side"}),
        ({"status": "forfeited", "forfeit_side": "home"}, {"home_goals", "away_goals"}),
    ],
)
def test_invalid_submissions(match, post, error_fields):
    form = _bound(match, **post)
    assert not form.is_valid()
    assert error_fields <= set(form.errors)


def test_validation_does_not_mutate_instance_and_save_is_forbidden(match):
    form = _bound(match, status="completed", home_goals=7, away_goals=3)
    assert form.is_valid(), form.errors
    assert match.home_goals is None
    assert match.status == Match.Status.SCHEDULED
    with pytest.raises(NotImplementedError, match="compare-and-swap"):
        form.save()
