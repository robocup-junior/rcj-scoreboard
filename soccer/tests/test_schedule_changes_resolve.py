"""Schedule change tests for resolving a match and the order of feeders and finals."""

import datetime
import re

import pytest
from auditlog.models import LogEntry

from core.tests.factories import StageFactory
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import MatchReferee, SoccerStageConfig
from soccer.schedule import warnings as registry
from soccer.schedule.changes import (
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
)
from soccer.schedule.timing import effective_match_duration
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.schedule_changes_helpers import MIN, change, data, url
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("with_assignments", [False, True])
def test_resolve_short_notice_shows_its_proposal_and_confirms_only_displayed_kinds(
    host_client, stage, monkeypatch, with_assignments
):
    from types import SimpleNamespace

    from django.utils import timezone

    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament)
    match = (
        scheduled_match(stage, field=field, start=at(tournament, 10))
        if with_assignments
        else pending_match(stage)
    )
    if with_assignments:
        assistant = MatchRefereeFactory(
            match=match,
            referee=eligible_referee(stage.league),
            role=MatchReferee.Role.ASSISTANT,
            pinned=True,
        )
        main = MatchRefereeFactory(
            match=match,
            referee=eligible_referee(stage.league),
            role=MatchReferee.Role.MAIN,
            pinned=False,
        )
    template = tournament.schedule_template
    template.referees_per_match = 2 if with_assignments else 0
    template.save()
    monkeypatch.setattr(
        "soccer.schedule.changes.timezone",
        SimpleNamespace(now=lambda: at(tournament, 8, 50), is_naive=timezone.is_naive),
    )
    payload = {"action": "resolve", "version": match.version}
    before = (match.scheduled_start, match.field_id, match.version)

    response = host_client.post(url(match), payload)

    assert response.status_code == 400
    assert response.context["schedule_needs_confirm"]
    assert response.context["schedule_confirm_kinds"] == [registry.SHORT_NOTICE]
    proposal = response.context["resolved_placement"]
    assert proposal.start == at(tournament, 9) and proposal.field == field
    html = response.content.decode()
    assert "Proposed schedule" in html and "09:00" in html
    assert "less than 30 minutes from now" in html
    resolve_form = next(
        form
        for form in re.findall(r"<form\b.*?</form>", html, flags=re.S)
        if 'value="resolve"' in form
    )
    assert 'name="confirm_kinds" value="short_notice"' in resolve_form
    assert 'name="confirm_blocked"' in resolve_form
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == before

    for kinds in ([], [registry.TEAM_REST]):
        refused = host_client.post(
            url(match), {**payload, "confirm_blocked": "1", "confirm_kinds": kinds}
        )
        assert refused.status_code == 400 and refused.context["schedule_needs_confirm"]
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == before

    accepted = host_client.post(
        url(match),
        {
            **payload,
            "confirm_blocked": "1",
            "confirm_kinds": response.context["schedule_confirm_kinds"],
        },
    )
    assert accepted.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == proposal.start and match.field == proposal.field
    assert match.version == 1
    if with_assignments:
        assistant.refresh_from_db()
        main.refresh_from_db()
        assert assistant.role == MatchReferee.Role.ASSISTANT and assistant.pinned
        assert main.role == MatchReferee.Role.MAIN and not main.pinned
        assert set(match.match_referees.values_list("pk", flat=True)) == {assistant.pk, main.pk}
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(match.pk)).latest(
        "pk"
    )
    assert "confirmed_short_notice" in entry.changes


@pytest.fixture
def planned_final_for_resolution(league):
    tournament = league.tournament
    slot_25(tournament)
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.rest_threshold_minutes = 25
    template.save()
    stage = StageFactory(league=league, stage_type="single_elim")
    open_field(tournament, end=datetime.time(14))
    feeders = [
        scheduled_match(
            stage,
            sequence=index,
            code=f"{league.abbrev}#1:SF{index}",
            field=open_field(tournament, end=datetime.time(14)),
            start=at(tournament, 10, 30),
        )
        for index in (1, 2)
    ]
    final = pending_match(
        stage,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {feeders[0].code}",
        away_placeholder=f"Winner of {feeders[1].code}",
    )
    return final, feeders


def test_resolve_pending_final_keeps_rest_after_its_feeders(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    before = [(match.scheduled_start, match.field_id, match.version) for match in feeders]

    response = host_client.post(url(final), {"action": "resolve", "version": final.version})

    assert response.status_code == 302
    final.refresh_from_db()
    latest_end = max(match.scheduled_start + effective_match_duration(match) for match in feeders)
    assert final.scheduled_start >= latest_end + 25 * MIN
    assert final.version == 1 and final.is_pairing_pending
    for match, saved in zip(feeders, before, strict=True):
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == saved


def test_resolve_pending_final_refuses_an_unscheduled_feeder(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    feeder = feeders[0]
    feeder.scheduled_start = None
    feeder.field = None
    feeder.save(update_fields=["scheduled_start", "field"])

    response = host_client.post(url(final), {"action": "resolve", "version": final.version})

    assert response.status_code == 400
    assert (
        f"waits for match {feeder.code} to be scheduled".lower()
        in response.content.decode().lower()
    )
    final.refresh_from_db()
    assert final.scheduled_start is None and final.field_id is None and final.version == 0
    feeder.refresh_from_db()
    assert feeder.scheduled_start is None and feeder.field_id is None


def test_manual_pending_final_before_its_feeders_requires_confirmation(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    field = next(
        field
        for field in final.stage.league.tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    payload = data(final, field, hour=9)

    response = host_client.post(url(final), payload)

    assert response.status_code == 400
    assert response.context["schedule_needs_confirm"]
    assert response.context["schedule_confirm_kinds"] == [registry.BEFORE_FEEDERS]
    assert 'name="confirm_kinds" value="before_feeders"' in response.content.decode()
    final.refresh_from_db()
    assert final.scheduled_start is None and final.field_id is None and final.version == 0
    refused = host_client.post(url(final), {**payload, "confirm_blocked": "1"})
    assert refused.status_code == 400
    final.refresh_from_db()
    assert final.scheduled_start is None and final.version == 0

    accepted = host_client.post(
        url(final),
        {
            **payload,
            "confirm_blocked": "1",
            "confirm_kinds": response.context["schedule_confirm_kinds"],
        },
    )
    assert accepted.status_code == 302
    final.refresh_from_db()
    assert final.scheduled_start == at(final.stage.league.tournament, 9)
    assert final.field == field and final.version == 1 and final.is_pairing_pending
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(final.pk)).latest(
        "pk"
    )
    assert "confirmed_before_feeders" in entry.changes


@pytest.mark.parametrize("with_team_overlap", [False, True])
def test_manual_warning_retry_keeps_current_confirmation_level(
    host_client, planned_final_for_resolution, monkeypatch, with_team_overlap
):
    from types import SimpleNamespace

    from django.utils import timezone

    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    template = tournament.schedule_template
    template.rest_threshold_minutes = 30
    template.save()
    field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    if with_team_overlap:
        final.home_team = feeders[0].home_team
        final.save(update_fields=["home_team"])
        scheduled_match(
            StageFactory(league=final.stage.league),
            field=open_field(tournament),
            start=at(tournament, 9),
            home_team=final.home_team,
        )
    clock = SimpleNamespace(value=at(tournament, 8, 29))
    monkeypatch.setattr(
        "soccer.schedule.changes.timezone",
        SimpleNamespace(now=lambda: clock.value, is_naive=timezone.is_naive),
    )
    payload = data(final, field, hour=9)

    def confirm(response):
        button = (
            "confirm_red"
            if response.context["schedule_level"] == registry.RED
            else "confirm_blocked"
        )
        return host_client.post(
            url(final),
            {**payload, button: "1", "confirm_kinds": response.context["schedule_confirm_kinds"]},
        )

    first = host_client.post(url(final), payload)
    assert first.status_code == 400
    assert registry.BEFORE_FEEDERS in first.context["schedule_confirm_kinds"]
    assert registry.SHORT_NOTICE not in first.context["schedule_confirm_kinds"]
    clock.value = at(tournament, 8, 31)
    second = confirm(first)
    assert second.status_code == 400
    assert {registry.BEFORE_FEEDERS, registry.SHORT_NOTICE} <= set(
        second.context["schedule_confirm_kinds"]
    )
    if with_team_overlap:
        assert registry.TEAM_OVERLAP in second.context["schedule_confirm_kinds"]
    third = confirm(second)
    extra_confirmation = third.status_code == 400
    if extra_confirmation:
        assert third.context["schedule_level"] == registry.RED
        assert confirm(third).status_code == 302  # The existing flow is recoverable.
    else:
        assert third.status_code == 302
    final.refresh_from_db()
    assert final.scheduled_start == at(tournament, 9)
    assert second.context["schedule_level"] == (
        registry.RED if with_team_overlap else registry.AMBER
    ), f"The current red warning needed an extra confirmation: {extra_confirmation}"
    assert not extra_confirmation


def test_batch_feeder_warning_uses_all_proposed_times(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    # Against the old 10:30 feeders, 10:00 would look invalid. The batch moves them too.
    changes = [change(feeder, feeder.field, at(tournament, 9)) for feeder in feeders]
    changes.append(change(final, field, at(tournament, 10)))

    change_schedule(changes)

    final.refresh_from_db()
    assert final.scheduled_start == at(tournament, 10)
    for feeder in feeders:
        feeder.refresh_from_db()
        assert feeder.scheduled_start == at(tournament, 9)


def test_batch_feeder_warning_detects_proposed_later_feeders(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    # Against the old 10:30 feeders, 11:00 would look valid. The batch moves them later.
    changes = [change(feeder, feeder.field, at(tournament, 12)) for feeder in feeders]
    changes.append(change(final, field, at(tournament, 11)))

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule(changes)

    assert caught.value.needs_confirm
    assert caught.value.confirm_kinds == {registry.BEFORE_FEEDERS}
    final.refresh_from_db()
    assert final.scheduled_start is None and final.version == 0
    for feeder in feeders:
        feeder.refresh_from_db()
        assert feeder.scheduled_start == at(tournament, 10, 30) and feeder.version == 0


@pytest.mark.parametrize("acceptance", ["kinds", "problems"])
def test_moving_feeder_after_fixed_final_warns_and_logs_the_override(
    planned_final_for_resolution, acceptance
):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    final.scheduled_start = at(tournament, 11, 30)
    final.field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    final.save(update_fields=["scheduled_start", "field"])
    saved_final = (final.scheduled_start, final.field_id, final.version)
    feeder = feeders[0]
    proposed = change(feeder, feeder.field, at(tournament, 12))

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([proposed], accepted_problems={(final.pk, registry.BEFORE_FEEDERS)})
    assert caught.value.confirm_kinds == {registry.BEFORE_FEEDERS}
    feeder.refresh_from_db()
    assert feeder.scheduled_start == at(tournament, 10, 30) and feeder.version == 0

    accepted = (
        {"confirmed_kinds": {registry.BEFORE_FEEDERS}}
        if acceptance == "kinds"
        else {"accepted_problems": {(feeder.pk, registry.BEFORE_FEEDERS)}}
    )
    change_schedule([proposed], **accepted)

    feeder.refresh_from_db()
    assert feeder.scheduled_start == at(tournament, 12) and feeder.version == 1
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved_final
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(feeder.pk)).latest(
        "pk"
    )
    assert "confirmed_before_feeders" in entry.changes
    # Re-saving only the assignments does not ask again about an unchanged accepted order.
    change_schedule([change(feeder, feeder.field, feeder.scheduled_start)])


def test_feeder_duration_override_uses_the_proposed_end(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    final.scheduled_start = at(tournament, 11, 30)
    final.field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    final.save(update_fields=["scheduled_start", "field"])
    feeder = feeders[0]
    proposed = ScheduleChange(
        feeder, feeder.version, feeder.scheduled_start, feeder.field, duration=75 * MIN
    )

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([proposed])

    assert caught.value.needs_confirm
    assert caught.value.confirm_kinds == {registry.BEFORE_FEEDERS}
    feeder.refresh_from_db()
    assert feeder.duration == 25 * MIN and feeder.version == 0


@pytest.mark.parametrize("earlier_slot_occupied", [False, True])
def test_resolve_feeder_respects_the_already_timed_final(
    host_client, tournament, league, earlier_slot_occupied
):
    slot_25(tournament)
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.rest_threshold_minutes = 0
    template.save()
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4, third_place_match=False)
    feeder, _other, final = plan_single_elim(stage)
    final.scheduled_start, final.field = at(tournament, 9, 25), field
    final.save(update_fields=["scheduled_start", "field"])
    if earlier_slot_occupied:
        scheduled_match(StageFactory(league=league), field=field)
    saved = (final.scheduled_start, final.field_id, final.version)
    feeder_before = (feeder.scheduled_start, feeder.field_id, feeder.version)

    response = host_client.post(url(feeder), {"action": "resolve", "version": feeder.version})

    feeder.refresh_from_db()
    if earlier_slot_occupied:
        assert response.status_code == 400
        assert "no valid slot" in response.content.decode().lower()
        assert (feeder.scheduled_start, feeder.field_id, feeder.version) == feeder_before
    else:
        assert response.status_code == 302
        assert feeder.scheduled_start == at(tournament, 9)
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved
