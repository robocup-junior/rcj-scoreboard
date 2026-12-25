"""Rescue setup pages: the fields."""

import pytest

from core.models import Field
from core.tests.factories import TournamentFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _error_messages,
    _run_stage,
)
from tests.helpers import make_caller, url
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_tournament():
    return TournamentFactory(is_public=False)


world = module_world(build_tournament)  # an empty tournament, built once for the module


# ---------------------------------------------------------------------------
# Fields CRUD (tournament-scoped)
# ---------------------------------------------------------------------------


def test_host_can_add_and_delete_field(client, world):
    tournament = world
    client.force_login(make_caller("host", tournament))

    resp = client.post(
        url("locations_add", tournament),
        {"group": "rescue", "table_type": "line", "prefix": "F", "count": "1"},
    )
    assert resp.status_code in (302, 303)
    field = Field.objects.get(tournament=tournament, name="F 1", group="rescue")

    resp = client.post(url("locations", tournament), {"action": "delete", "pk": field.pk})
    assert resp.status_code in (302, 303)
    assert not Field.objects.filter(pk=field.pk).exists()


# ---------------------------------------------------------------------------
# Delete guards and schedule name validation
# ---------------------------------------------------------------------------


def test_field_delete_refused_when_pending_run_references_it(client, world):
    tournament = world
    stage = _run_stage(tournament)
    round_ = RescueRoundFactory(stage=stage)
    field = RescueFieldFactory(tournament=tournament)
    RescueRunFactory(stage=stage, round=round_, field=field, status=RescueRun.Status.PENDING)
    client.force_login(make_caller("host", tournament))

    resp = client.post(url("locations", tournament), {"action": "delete", "pk": field.pk})
    assert resp.status_code in (302, 303)
    assert _error_messages(resp)
    assert Field.objects.filter(pk=field.pk).exists()
