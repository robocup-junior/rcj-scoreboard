"""The preparation -> schedule -> judge -> correction workflow."""

import io
import json
from datetime import UTC, date, datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue.constants import RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.forms import RescueRunForm, RescueScheduleGeneratorForm
from rescue.models import RescueField, RescueRound, RescueRun
from rescue.tests.factories import (
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from rescue.tests.test_views import _member, _run_stage
from rescue.workflow import RunTimeField
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def workflow(client):
    tournament = TournamentFactory(
        start_date=date(2026, 7, 17), end_date=date(2026, 7, 19), timezone="Asia/Tokyo"
    )
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, team=TeamFactory(league=stage.league))
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return tournament, stage, run


def url(name, tournament, stage, **kwargs):
    return reverse(
        "rescue:" + name,
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk, **kwargs},
    )


def edit_data(run, version, **kwargs):
    return {
        "field": run.field_id,
        "map": run.map_id,
        "status": RescueRun.Status.SCORED,
        "score": 50,
        "time_seconds": "02:35",
        "adjustment": 0,
        "version": version,
        **kwargs,
    }


@pytest.mark.parametrize(
    ("raw", "seconds"), [("00:00", 0), ("02:35", 155), ("12:59", 779), ("155", 155)]
)
def test_stopwatch_parser_keeps_seconds(raw, seconds):
    field = RunTimeField()
    assert field.clean(raw) == seconds
    assert field.prepare_value(seconds) == f"{seconds // 60:02d}:{seconds % 60:02d}"


@pytest.mark.parametrize("raw", ["2:60", "-1", "1.5", "2:3", "1:02:03"])
def test_stopwatch_parser_rejects_ambiguous_values(raw):
    with pytest.raises(ValidationError):
        RunTimeField().clean(raw)


def test_edit_accepts_time_and_enforces_map_limit(client, workflow):
    tournament, stage, run = workflow
    target = url("stage_run_edit", tournament, stage, run_pk=run.pk)
    version = client.get(target).context["run_version"]
    response = client.post(target, edit_data(run, version))
    assert response.status_code == 302
    run.refresh_from_db()
    assert run.time_seconds == 155
    html = client.get(target).content.decode()
    assert 'value="02:35"' in html and "Score adjustment (%)" in html
    response = client.post(target, edit_data(run, run.updated_at.isoformat(), time_seconds="08:01"))
    assert response.status_code == 400
    assert b"cannot exceed 08:00" in response.content
    run.refresh_from_db()
    assert run.time_seconds == 155


def test_reset_clears_every_result_without_retyping_required_fields(client, workflow):
    tournament, stage, run = workflow
    run.status = RescueRun.Status.SIGNED
    run.score, run.raw_score, run.time_seconds, run.adjustment = 50, 60, 155, -10
    run.judge_log = {"tiles": {"0": ["obstacle"]}, "confirmation": {"team": True}}
    run.save()
    target = url("stage_run_edit", tournament, stage, run_pk=run.pk)
    version = client.get(target).context["run_version"]
    response = client.post(target, {"action": "reset", "version": version})
    assert response.status_code == 302
    run.refresh_from_db()
    assert (
        run.status,
        run.score,
        run.raw_score,
        run.time_seconds,
        run.adjustment,
        run.judge_log,
    ) == (RescueRun.Status.PENDING, 0, 0, 0, 0, {})
    assert (run.team_id, run.field_id, run.map_id) == (
        workflow[2].team_id,
        workflow[2].field_id,
        workflow[2].map_id,
    )


def test_stale_reset_and_unauthorized_reset_cannot_clear_result(client, workflow):
    tournament, stage, run = workflow
    target = url("stage_run_edit", tournament, stage, run_pk=run.pk)
    version = client.get(target).context["run_version"]
    run.score = 99
    run.save()
    assert client.post(target, {"action": "reset", "version": version}).status_code == 409
    client.force_login(UserFactory())
    assert (
        client.post(target, {"action": "reset", "version": run.updated_at.isoformat()}).status_code
        == 403
    )
    run.refresh_from_db()
    assert run.score == 99


def test_draft_excluded_from_manual_and_generator_choices(client, workflow):
    tournament, stage, run = workflow
    draft = RescueMapFactory(stage=stage, is_finished=False)
    for form, field in [
        (RescueRunForm(stage=stage, instance=run), "map"),
        (RescueScheduleGeneratorForm(stage=stage), "maps"),
    ]:
        assert draft not in form.fields[field].queryset
        assert run.map in form.fields[field].queryset
    target = url("stage_run_edit", tournament, stage, run_pk=run.pk)
    version = client.get(target).context["run_version"]
    response = client.post(target, edit_data(run, version, map=draft.pk))
    assert response.status_code == 400
    run.refresh_from_db()
    assert run.map_id != draft.pk


@pytest.mark.parametrize("stage_type", [RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE])
def test_judge_records_time_and_requires_both_confirmations(client, workflow, stage_type):
    tournament, _stage, _run = workflow
    stage = _run_stage(tournament, stage_type=stage_type, league=_stage.league)
    run = RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage))
    suffix = "line" if stage_type == RESCUE_STAGE_TYPE_LINE else "maze"
    target = url("stage_run_judge_" + suffix, tournament, stage, run_pk=run.pk)
    data = {"judge_log_json": json.dumps({"tiles": {}}), "time_seconds": "08:01"}
    assert client.post(target, data).status_code == 400
    data.update(time_seconds="02:35", action="sign", team_confirmed="on")
    assert client.post(target, data).status_code == 400
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    data["referee_confirmed"] = "on"
    assert client.post(target, data).status_code == 302
    run.refresh_from_db()
    assert (run.status, run.time_seconds) == (RescueRun.Status.SIGNED, 155)
    assert run.judge_log["confirmation"]["team"] is True
    # A second scoring request cannot overwrite the signed result.
    assert client.post(target, {"judge_log_json": "{}", "time_seconds": "00:01"}).status_code == 302
    run.refresh_from_db()
    assert (run.status, run.time_seconds) == (RescueRun.Status.SIGNED, 155)


@pytest.mark.parametrize("stage_type", [RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE])
def test_map_becoming_draft_blocks_judge_and_keeps_history_readable(client, workflow, stage_type):
    tournament, old_stage, _run = workflow
    stage = _run_stage(tournament, stage_type=stage_type, league=old_stage.league)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=42)
    suffix = "line" if stage_type == RESCUE_STAGE_TYPE_LINE else "maze"
    target = url("stage_run_judge_" + suffix, tournament, stage, run_pk=run.pk)
    assert client.get(target).context["locked"] is False
    run.map.is_finished = False
    run.map.save()
    response = client.get(target)
    assert response.status_code == 200 and response.context["locked"] is True
    assert b"42 points" in response.content
    assert client.post(target, {"judge_log_json": "{}"}).status_code == 302
    run.refresh_from_db()
    assert run.score == 42


def csv_preview(client, tournament, stage, run, *, start="2026-07-17T09:00"):
    content = f"Round,Team,Map,Field,StartTime,NormalizationGroupId\n,,{run.map.name},{run.field.name},{start},1\n"
    upload = io.BytesIO(content.encode())
    upload.name = "schedule.csv"
    return client.post(
        url("stage_schedule", tournament, stage), {"action": "import_csv", "file": upload}
    )


def test_csv_rejects_draft_before_preview(client, workflow):
    tournament, stage, run = workflow
    run.map.is_finished = False
    run.map.save()
    response = csv_preview(client, tournament, stage, run)
    assert response.status_code == 400
    assert b"is Draft" in response.content


@pytest.mark.parametrize("change", ["draft", "dates"])
def test_preview_rechecks_current_map_and_tournament_dates_at_save(client, workflow, change):
    tournament, stage, run = workflow
    assert csv_preview(client, tournament, stage, run).status_code == 302
    if change == "draft":
        run.map.is_finished = False
        run.map.save()
    else:
        tournament.start_date, tournament.end_date = date(2026, 7, 18), date(2026, 7, 19)
        tournament.save()
    before = stage.rescue_runs.count()
    response = client.post(
        url("stage_schedule", tournament, stage), {"action": "execute"}, follow=True
    )
    assert response.status_code == 200
    assert b"No runs saved" in response.content
    assert stage.rescue_runs.count() == before


def test_dates_use_local_tournament_day_for_csv_and_defaults(client, workflow):
    tournament, stage, run = workflow
    # 15:30 UTC is July 17 in Tokyo, so it is within the tournament.
    assert (
        csv_preview(client, tournament, stage, run, start="2026-07-16T15:30:00+00:00").status_code
        == 302
    )
    assert (
        csv_preview(client, tournament, stage, run, start="2026-07-19T15:01:00+00:00").status_code
        == 400
    )
    form = RescueScheduleGeneratorForm(stage=stage)
    assert form.fields["start_time"].initial == datetime(2026, 7, 17, 0, 0, tzinfo=UTC)
    assert form.fields["schedule_mode"].initial == "scrambled"


def test_generated_runs_cannot_spill_past_tournament_end(client, workflow):
    tournament, stage, run = workflow
    tournament.end_date = tournament.start_date
    tournament.save()
    rounds = [RescueRoundFactory(tournament=tournament) for _ in range(2)]
    maps = [run.map, RescueMapFactory(stage=stage)]
    response = client.post(
        url("stage_schedule", tournament, stage),
        {
            "action": "generate",
            "teams": [run.team_id],
            "rounds": [r.pk for r in rounds],
            "fields_": [run.field_id],
            "maps": [m.pk for m in maps],
            "days": 2,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert response.status_code == 400
    assert b"within the tournament dates" in response.content


@pytest.mark.parametrize(
    ("plural", "model", "prefix"), [("rounds", RescueRound, "R"), ("fields", RescueField, "F")]
)
def test_bulk_names_continue_and_sort_naturally(client, workflow, plural, model, prefix):
    tournament, stage, _run = workflow
    with unlogged_writes("test data: rename the existing rows"):
        model.objects.filter(tournament=tournament).update(name="Practice")
    model.objects.create(tournament=tournament, name=prefix + "2")
    model.objects.create(tournament=tournament, name=prefix + "10")
    target = reverse("rescue:" + plural, kwargs={"slug": tournament.slug})
    response = client.post(target, {"action": "bulk", "prefix": prefix, "count": 2}, follow=True)
    assert response.status_code == 200
    names = [obj.name for obj in response.context[plural]]
    assert names.index(prefix + "2") < names.index(prefix + "10")
    assert prefix + "11" in names and prefix + "12" in names
    assert client.post(target, {"name": "Final"}).status_code == 302
    assert model.objects.filter(tournament=tournament, name="Final").exists()
    form = RescueScheduleGeneratorForm(stage=stage)
    key = "rounds" if plural == "rounds" else "fields_"
    choices = [label for _value, label in form.fields[key].choices]
    assert choices.index(prefix + "2") < choices.index(prefix + "10")


def test_generator_post_rejects_a_draft_map(client, workflow):
    tournament, stage, run = workflow
    run.map.is_finished = False
    run.map.save()
    round_ = RescueRoundFactory(tournament=tournament)
    response = client.post(
        url("stage_schedule", tournament, stage),
        {
            "action": "generate",
            "teams": [run.team_id],
            "rounds": [round_.pk],
            "fields_": [run.field_id],
            "maps": [run.map_id],
            "days": 1,
            "slot_minutes": 12,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert response.status_code == 400
    assert "maps" in response.context["generator_form"].errors
    assert stage.rescue_runs.count() == 1


@pytest.mark.parametrize("stage_type", [RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE])
@pytest.mark.parametrize(
    "status", [RescueRun.Status.RUNNING, RescueRun.Status.SCORED, RescueRun.Status.SIGNED]
)
def test_played_draft_can_be_marked_ready_without_changing_course_or_results(
    client, workflow, stage_type, status
):
    from auditlog.models import LogEntry

    tournament, old_stage, _old_run = workflow
    stage = _run_stage(tournament, stage_type=stage_type, league=old_stage.league)
    map_ = RescueMapFactory(
        stage=stage, is_finished=False, definition={"finished": False, "course": "original"}
    )
    run = RescueRunFactory(
        stage=stage,
        map=map_,
        status=status,
        score=42,
        raw_score=47,
        time_seconds=155,
        judge_log={"tiles": {"original": True}},
    )
    before_map = type(map_).objects.values().get(pk=map_.pk)
    before_run = RescueRun.objects.values().get(pk=run.pk)
    edit_target = url("stage_run_edit", tournament, stage, run_pk=run.pk)
    version = client.get(edit_target).context["run_version"]
    assert client.post(edit_target, edit_data(run, version, status=status)).status_code == 400
    target = url("stage_map_editor", tournament, stage, map_pk=map_.pk)
    assert b"Mark map Ready" in client.get(target).content
    # Even a forged request cannot use recovery to edit the played course.
    response = client.post(
        target,
        {
            "action": "mark_ready",
            "duration_seconds": 1,
            "width": 20,
            "name": "Changed",
            "definition_json": '{"tiles": {}}',
        },
    )
    assert response.status_code == 302
    after_map = type(map_).objects.values().get(pk=map_.pk)
    assert after_map.pop("is_finished") is True
    before_map.pop("is_finished")
    assert after_map.pop("updated_at") > before_map.pop("updated_at")
    assert after_map == before_map
    assert RescueRun.objects.values().get(pk=run.pk) == before_run
    # The factory's CREATE entry aside (#344 audits RescueMap), recovery is one UPDATE.
    updates = LogEntry.objects.get_for_object(map_).filter(action=LogEntry.Action.UPDATE)
    audit = updates.get()
    assert audit.actor_id == response.wsgi_request.user.pk
    assert audit.changes_dict["is_finished"] == ["False", "True"]
    assert audit.additional_data["operation"] == "mark_ready"
    assert audit.additional_data["tournament_id"] == tournament.pk
    # Recovery is idempotent and cannot add an audit entry for a non-change.
    assert client.post(target, {"action": "mark_ready"}).status_code == 302
    assert updates.count() == 1
    response = client.post(edit_target, edit_data(run, version, status=status, score=43))
    assert response.status_code == 302
    run.refresh_from_db()
    assert (run.map_id, run.status, run.score, run.time_seconds) == (map_.pk, status, 43, 155)
    # Ordinary editing still cannot alter geometry or duration after recovery.
    assert (
        client.post(
            target, {"action": "save", "duration_seconds": 1, "definition_json": "{}"}
        ).status_code
        == 302
    )
    map_.refresh_from_db()
    assert map_.duration_seconds == before_map["duration_seconds"]
    assert map_.definition == before_map["definition"]


def test_map_readiness_recovery_requires_map_configuration_access(client, workflow):
    from rescue.tests.test_views import _staff

    tournament, stage, run = workflow
    run.map.is_finished = False
    run.map.save()
    run.status = RescueRun.Status.SCORED
    run.save()
    target = url("stage_map_editor", tournament, stage, map_pk=run.map_id)
    client.force_login(_staff(tournament, "rescue.judge"))
    assert client.post(target, {"action": "mark_ready"}).status_code == 403
    run.map.refresh_from_db()
    assert run.map.is_finished is False


def test_unrelated_score_correction_preserves_legacy_date_seconds_and_over_limit_time(
    client, workflow
):
    import re

    tournament, stage, run = workflow
    run.status = RescueRun.Status.SCORED
    run.start_time = datetime(2026, 7, 14, 0, 0, 33, 123456, tzinfo=UTC)
    run.time_seconds = 678  # A legacy time beyond the map's 08:00 limit.
    run.save()
    target = url("stage_run_edit", tournament, stage, run_pk=run.pk)
    page = client.get(target)
    displayed_start = re.search(r'name="start_time"[^>]*value="([^"]+)"', page.content.decode())[1]
    response = client.post(
        target,
        edit_data(
            run,
            page.context["run_version"],
            score=43,
            time_seconds=run.time_display,
            start_time=displayed_start,
            comment="Corrected score",
        ),
    )
    assert response.status_code == 302
    run.refresh_from_db()
    assert (run.score, run.comment) == (43, "Corrected score")
    assert run.time_seconds == 678
    assert run.start_time == datetime(2026, 7, 14, 0, 0, 33, 123456, tzinfo=UTC)
    # Changed invalid values must still fail, even for imported runs.
    response = client.post(
        target,
        edit_data(
            run, run.updated_at.isoformat(), time_seconds="11:19", start_time=displayed_start
        ),
    )
    assert response.status_code == 400
    assert "time_seconds" in response.context["form"].errors
    response = client.post(
        target,
        edit_data(
            run,
            run.updated_at.isoformat(),
            time_seconds=run.time_display,
            start_time="2026-07-15T09:00",
        ),
    )
    assert response.status_code == 400
    assert "start_time" in response.context["form"].errors
    # A changed map also revalidates an unchanged old elapsed time.
    shorter = RescueMapFactory(stage=stage, duration_seconds=60)
    response = client.post(
        target,
        edit_data(
            run,
            run.updated_at.isoformat(),
            map=shorter.pk,
            time_seconds=run.time_display,
            start_time=displayed_start,
        ),
    )
    assert response.status_code == 400
    assert "time_seconds" in response.context["form"].errors
