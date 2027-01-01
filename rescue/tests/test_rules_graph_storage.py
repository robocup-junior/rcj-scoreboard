"""Rule graphs in storage: versions, the judge log, old-format rows, a stored graph that cannot score."""

import pytest

from rescue.constants import RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRun
from rescue.rules.models import RescueStageRules
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.rules_helpers import (
    host_client,
    small_rules,
    stage_url,
    use_definition,
)
from rescue.tests.views_helpers import (
    _judge_url,
    _run_stage,
    _simulation_run,
    _simulation_stage,
)

pytestmark = pytest.mark.django_db

OLD_FORMAT = {"schema": 1, "elements": [], "bonuses": [], "multipliers": [], "deductions": []}


def test_a_rule_set_in_an_old_format_never_500s(client):
    # Each stage type's judge screen is one view, so the default run takes one of each type and
    # both old formats between them (about 3 s per stage): a stage cannot take a second format.
    cases = (
        (OLD_FORMAT, _run_stage()),
        ({**small_rules(), "version": 3}, _run_stage(stage_type="maze")),
        (OLD_FORMAT, _simulation_stage()),
    )
    for stored, stage in cases:
        tournament = stage.league.tournament
        host_client(client, tournament)
        use_definition(stage, stored)
        if stage.stage_type == RESCUE_STAGE_TYPE_SIMULATION:
            run = _simulation_run(stage, status=RescueRun.Status.PENDING)
            data = {"score": 3, "minutes": 1, "seconds": 2}
        else:
            run = RescueRunFactory(
                stage=stage, map=RescueMapFactory(stage=stage), status=RescueRun.Status.PENDING
            )
            data = {}
        url = _judge_url(stage, run)
        assert client.get(url).status_code == 200
        if stage.stage_type == RESCUE_STAGE_TYPE_SIMULATION:
            assert b"no scoring rules yet" in client.post(url, data, follow=True).content
        run.refresh_from_db()
        assert run.status == RescueRun.Status.PENDING

        rules = client.get(stage_url("rescue:stage_rules", stage), follow=True)
        assert rules.status_code == 200 and b"old format" in rules.content
        assert client.get(stage_url("rescue:stage", stage)).status_code == 200
        assert client.get(stage_url("rescue:stage_rescore", stage)).status_code == 200
        rule_set = RescueStageRules.objects.get(stage=stage).rule_set
        editor = client.get(stage_url("rescue:rule_set_edit", stage, rule_set=rule_set.pk))
        assert editor.status_code == 200 and b"old format" in editor.content
