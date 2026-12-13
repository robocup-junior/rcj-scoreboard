"""``RescueRun.length``: the round's slot, else the stage rule set's Time limit, else the default;
never under ``MIN_LENGTH``."""

import datetime

import pytest

from rescue.models import RescueRun
from rescue.rules.models import RescueStageRules
from rescue.rules.service import time_limit
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db


def minutes(run) -> int:
    return int(run.length.total_seconds() // 60)


def set_limit(stage, limit):
    rules = stage.rescue_rules.rule_set
    for node in rules.definition["nodes"]:
        if node["type"] == "time":
            node["settings"]["limit"] = limit
    rules.save()


def test_a_run_with_a_round_holds_its_field_for_the_rounds_slot():
    stage = _run_stage()
    run = RescueRunFactory(stage=stage, round=RescueRoundFactory(stage=stage, slot_minutes=17))
    assert minutes(run) == 17


@pytest.mark.parametrize(("limit", "expected"), [(1200, 20), (300, 10), (None, 10)])
def test_a_run_with_no_round_holds_its_field_for_the_rules_time_limit_at_least_the_floor(
    limit, expected
):
    stage = _run_stage()
    set_limit(stage, limit)
    run = RescueRunFactory(stage=stage, round=None)
    assert time_limit(stage.pk) == limit
    assert minutes(run) == expected


def test_a_stage_with_no_rule_set_has_no_limit_and_its_run_uses_the_default_floor():
    stage = _run_stage()
    RescueStageRules.objects.filter(stage=stage).delete()
    run = RescueRunFactory(stage=stage, round=None)
    assert time_limit(stage.pk) is None
    assert run.length == max(RescueRun.MIN_LENGTH, RescueRun.DEFAULT_LENGTH)
    assert RescueRun(round=None).length >= datetime.timedelta(minutes=8)
