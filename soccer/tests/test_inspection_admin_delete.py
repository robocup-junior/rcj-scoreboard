"""Django admin: a robot, team or match goes with its inspections; an inspection never alone."""

import datetime as dt

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import Team
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import (
    Inspection,
    InspectionCondition,
    InspectionResult,
    Robot,
)
from inspection.tests.factories import (
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.facets import facet

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

DELETE = LogEntry.Action.DELETE


def _world(league, stage, with_match):
    """A robot with a Conditional inspection, its measurement and condition; for a match when
    ``with_match`` (a team that played a match is protected, so the team case has none)."""
    LeagueInspectionFactory(league=league, category="infrared", robots_per_team=1)
    team = TeamFactory(league=league)
    robot = RobotFactory(team=team, number=1)
    match = None
    if with_match:
        match = MatchFactory(
            stage=stage,
            home_team=team,
            scheduled_start=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        )
    record = InspectionFactory(
        robot=robot, occasion=KIND.key(match) if match else "", result="conditional"
    )
    measurement = InspectionResult.objects.create(
        inspection=record, criterion_key="weight_g", value_number=1200, passed=True
    )
    condition = InspectionCondition.objects.create(inspection=record, text="Tape the handle")
    return {
        "team": team,
        "robot": robot,
        "match": match,
        "record": record,
        "rows": [(InspectionResult, measurement.pk), (InspectionCondition, condition.pk)],
    }


PARENTS = {"robot": Robot, "team": Team, "match": Match}


def _admin_delete(client, kind, parent, via):
    model = PARENTS[kind]
    name = f"admin:{model._meta.app_label}_{model._meta.model_name}"
    if via == "page":
        # The match admin asks for the unchecked-edit tick; the other admins ignore it.
        data = {"post": "yes", "understood": "on"}
        return client.post(reverse(f"{name}_delete", args=[parent.pk]), data)
    return client.post(
        reverse(f"{name}_changelist"),
        {"action": "delete_selected", "_selected_action": [parent.pk], "post": "yes"},
    )


def _deleted(model, pk):
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(model), object_pk=str(pk), action=DELETE
    )


# clause: IN-04.q35-1
# clause: IN-04.q35-2
# The match admin has no bulk delete (soccer.admin.UncheckedEditMixin).
@pytest.mark.django_db
def test_admin_deletes_a_robot_team_or_match_with_its_inspections(request, client, league, stage):
    """Facets share one test: each admin delete builds its own world and is rolled back."""
    superuser = client
    superuser.force_login(UserFactory(is_superuser=True, is_staff=True))
    for kind, via in [("robot", "page"), ("robot", "action"), ("team", "page"), ("match", "page")]:
        with facet(request, league, stage):
            world = _world(league, stage, with_match=kind == "match")
            parent = world[kind]
            confirm = superuser.get(
                reverse(
                    f"admin:{PARENTS[kind]._meta.app_label}_{PARENTS[kind]._meta.model_name}_delete",
                    args=[parent.pk],
                )
            )
            assert confirm.status_code == 200
            assert not confirm.context["perms_lacking"]  # the inspection does not block it
            record = world["record"]
            response = _admin_delete(superuser, kind, parent, via)
            assert response.status_code == 302, (kind, via, response.content[:300])
            assert not PARENTS[kind].objects.filter(pk=parent.pk).exists(), (kind, via)
            assert not Inspection.objects.filter(pk=record.pk).exists(), (kind, via)
            for model, pk in world["rows"]:
                assert not model.objects.filter(pk=pk).exists(), (kind, via)
            # Each deleted inspection is logged with what it went with; the parent's own entry
            # is not marked.
            entry = _deleted(Inspection, record.pk).get()
            assert entry.additional_data["removed_with"] == kind
            for model, pk in world["rows"]:
                assert _deleted(model, pk).count() == 1
            own = _deleted(PARENTS[kind], parent.pk).get()
            assert "removed_with" not in (own.additional_data or {})

    # clause: IN-04.q35-3
    with facet(request, league, stage):  # the admin never deletes an inspection or its rows alone
        world = _world(league, stage, with_match=True)
        record = world["record"]
        measurement_pk = world["rows"][0][1]
        change = superuser.get(reverse("admin:inspection_inspection_change", args=[record.pk]))
        assert change.status_code == 200
        assert "deletelink" not in change.content.decode()  # no delete button
        result = record.result
        changed = reverse("admin:inspection_inspection_change", args=[record.pk])
        assert superuser.post(changed, {"result": "fail"}).status_code == 403
        record.refresh_from_db()
        assert record.result == result != "fail"
        for name in ("inspection_inspection", "inspection_inspectionresult"):
            changelist = superuser.get(reverse(f"admin:{name}_changelist"))
            assert "delete_selected" not in changelist.content.decode()  # no delete action
        url = reverse("admin:inspection_inspection_delete", args=[record.pk])
        assert superuser.post(url, {"post": "yes"}).status_code == 403
        url = reverse("admin:inspection_inspectionresult_delete", args=[measurement_pk])
        assert superuser.post(url, {"post": "yes"}).status_code == 403
        superuser.post(
            reverse("admin:inspection_inspection_changelist"),
            {"action": "delete_selected", "_selected_action": [record.pk], "post": "yes"},
        )
        assert superuser.get(reverse("admin:inspection_inspection_add")).status_code == 403
        assert Inspection.objects.filter(pk=record.pk).exists()
        assert InspectionResult.objects.filter(pk=measurement_pk).exists()
        assert not _deleted(Inspection, record.pk).exists()
