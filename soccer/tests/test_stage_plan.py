"""The stage plan service shared by the format suggestions and the setup wizard (#310 W5)."""

import pytest
from django.core.exceptions import ValidationError

from core.models import Stage
from core.setup import setup_templates
from core.tests.factories import LeagueFactory
from soccer.stages.plan import StageSpec, check_plan, create_stage_plan, specs_from_template

pytestmark = pytest.mark.django_db


def _standard(rounds=4):
    plan = setup_templates.load("rcj-standard").soccer.stage_plan
    return specs_from_template(plan, swiss_rounds=rounds)


def test_the_standard_plan_is_swiss_then_a_top_four_bracket_with_a_third_place_match():
    swiss, finals = _standard(rounds=5)
    assert (swiss.name, swiss.swiss_rounds, swiss.num_qualifiers) == ("Swiss", 5, 4)
    assert (finals.name, finals.se_bracket_size, finals.knockout_format) == (
        "Finals",
        4,
        "bracket",
    )
    assert finals.third_place_match is True


def test_a_plan_whose_qualifiers_do_not_fill_the_knockout_is_refused_and_makes_nothing():
    league = LeagueFactory()
    specs = [
        StageSpec("Swiss", "swiss", swiss_rounds=3, num_qualifiers=5),
        StageSpec("Finals", "single_elim", se_bracket_size=4),
    ]
    with pytest.raises(ValidationError, match="sends 5 to Finals"):
        create_stage_plan(league, specs)
    assert not Stage.objects.filter(league=league).exists()


@pytest.mark.parametrize(
    "spec",
    [
        StageSpec("K", "single_elim", se_bracket_size=6),
        StageSpec("K", "single_elim", se_bracket_size=5, knockout_format="page_playoff"),
        StageSpec("K", "single_elim", se_bracket_size=8, knockout_format="final_third"),
    ],
)
def test_an_invalid_knockout_size_is_refused(spec):
    with pytest.raises(ValidationError):
        check_plan([spec])
