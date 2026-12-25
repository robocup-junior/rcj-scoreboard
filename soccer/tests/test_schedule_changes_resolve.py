"""Schedule change tests for Schedule automatically (one match, from the calendar's match
panel) and the order of feeders and finals."""

import datetime

import pytest

from core.tests.factories import StageFactory
from soccer.models import MatchReferee
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError
from soccer.schedule.timing import effective_match_duration
from soccer.tests.audit_helpers import log_entries
from soccer.tests.calendar_moves_helpers import resolve
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.schedule_changes_helpers import (
    MIN,
    _seven_oclock_now,
    change_schedule,
    slot_change,
)
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from tests.facets import scenario
from tests.helpers import change, post_json, url

pytestmark = pytest.mark.django_db


def _free_field(tournament, feeders):
    """A table none of the ``feeders`` plays on."""
    return tournament.fields.exclude(pk__in=[feeder.field_id for feeder in feeders]).first()


def facet_resolve_short_notice_names_its_proposal_in_the_notice_and_confirms_only_shown_kinds(
    host_client, stage
):
    tournament = stage.league.tournament
    to_nine = _seven_oclock_now(tournament)
    slot_25(tournament)
    field = open_field(tournament)  # opens at 09:00, the proposal
    match = scheduled_match(stage, field=field, start=at(tournament, 10))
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
    template.referees_per_match = 2
    assert template.rest_threshold_minutes == 30
    threshold = template.rest_threshold_minutes = to_nine + 10  # 09:00 is short notice
    template.save()
    before = (match.scheduled_start, match.field_id, match.version)

    response = resolve(host_client, match)

    assert response.status_code == 409
    asked = response.json()
    assert asked["needs_confirm"] and not asked["strong"]
    assert asked["kinds"] == [registry.SHORT_NOTICE]
    # The notice names the slot it found first, then why it asks.
    assert asked["warnings"][0].startswith("Proposed:") and "09:00" in asked["warnings"][0]
    assert field.name in asked["warnings"][0]
    assert any(f"less than {threshold} minutes from now" in line for line in asked["warnings"])
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == before

    refused = resolve(host_client, match, confirm={"kinds": [registry.TEAM_REST]})
    assert refused.status_code == 409 and refused.json()["needs_confirm"]
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == before

    accepted = resolve(host_client, match, confirm={"kinds": asked["kinds"]})
    assert accepted.status_code == 200 and "automatically" in accepted.json()["message"]
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9) and match.field == field
    assert match.version == 1
    assistant.refresh_from_db()
    main.refresh_from_db()
    assert assistant.role == MatchReferee.Role.ASSISTANT and assistant.pinned
    assert main.role == MatchReferee.Role.MAIN and not main.pinned
    assert set(match.match_referees.values_list("pk", flat=True)) == {assistant.pk, main.pk}
    entry = log_entries(match).last()
    assert "confirmed_short_notice" in entry.changes


@pytest.fixture
def planned_final_for_resolution(league):
    tournament = league.tournament
    slot_25(tournament)
    change(tournament.schedule_template, referees_per_match=0, rest_threshold_minutes=25)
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


def facet_resolve_pending_final_keeps_rest_after_its_feeders(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    before = [(match.scheduled_start, match.field_id, match.version) for match in feeders]

    response = resolve(host_client, final)

    assert response.status_code == 200
    final.refresh_from_db()
    latest_end = max(match.scheduled_start + effective_match_duration(match) for match in feeders)
    assert final.scheduled_start >= latest_end + 25 * MIN
    assert final.version == 1 and final.is_pairing_pending
    for match, saved in zip(feeders, before, strict=True):
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == saved


def facet_resolve_pending_final_refuses_an_unscheduled_feeder(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    feeder = feeders[0]
    change(feeder, scheduled_start=None, field=None)

    response = resolve(host_client, final)

    assert response.status_code == 400
    assert (
        f"waits for match {feeder.code} to be scheduled".lower() in response.json()["error"].lower()
    )
    final.refresh_from_db()
    assert final.scheduled_start is None and final.field_id is None and final.version == 0
    feeder.refresh_from_db()
    assert feeder.scheduled_start is None and feeder.field_id is None


def facet_moving_a_pending_final_before_its_feeders_asks_first(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = _free_field(tournament, feeders)
    address = url("calendar_move", tournament)
    payload = {
        "match": final.pk,
        "version": final.version,
        "start": f"{tournament.start_date.isoformat()}T09:00",
        "table": field.pk,
    }

    response = post_json(host_client, address, payload, tokens=True)

    assert response.status_code == 409
    asked = response.json()
    assert asked["needs_confirm"] and registry.BEFORE_FEEDERS in asked["kinds"]
    final.refresh_from_db()
    assert final.scheduled_start is None and final.field_id is None and final.version == 0
    # A confirmation that carries no kinds accepts nothing.
    assert (
        post_json(host_client, address, {**payload, "confirm": {}}, tokens=True).status_code == 409
    )
    final.refresh_from_db()
    assert final.scheduled_start is None and final.version == 0

    accepted = post_json(
        host_client, address, {**payload, "confirm": {"kinds": asked["kinds"]}}, tokens=True
    )
    assert accepted.status_code == 200
    final.refresh_from_db()
    assert final.scheduled_start == at(tournament, 9)
    assert final.field == field and final.version == 1 and final.is_pairing_pending
    entry = log_entries(final).last()
    assert "confirmed_before_feeders" in entry.changes


def facet_batch_feeder_warning_uses_all_proposed_times(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = _free_field(tournament, feeders)
    # Against the old 10:30 feeders, 10:00 would look invalid. The batch moves them too.
    changes = [slot_change(feeder, feeder.field, at(tournament, 9)) for feeder in feeders]
    changes.append(slot_change(final, field, at(tournament, 10)))

    change_schedule(changes)

    final.refresh_from_db()
    assert final.scheduled_start == at(tournament, 10)
    for feeder in feeders:
        feeder.refresh_from_db()
        assert feeder.scheduled_start == at(tournament, 9)


def facet_batch_feeder_warning_detects_proposed_later_feeders(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = _free_field(tournament, feeders)
    # Against the old 10:30 feeders, 11:00 would look valid. The batch moves them later.
    changes = [slot_change(feeder, feeder.field, at(tournament, 12)) for feeder in feeders]
    changes.append(slot_change(final, field, at(tournament, 11)))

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
def facet_moving_feeder_after_fixed_final_warns_and_logs_the_override(
    planned_final_for_resolution, acceptance
):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    final.scheduled_start = at(tournament, 11, 30)
    final.field = _free_field(tournament, feeders)
    final.save(update_fields=["scheduled_start", "field"])
    saved_final = (final.scheduled_start, final.field_id, final.version)
    feeder = feeders[0]
    proposed = slot_change(feeder, feeder.field, at(tournament, 12))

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
    entry = log_entries(feeder).last()
    assert "confirmed_before_feeders" in entry.changes
    # Re-saving only the assignments does not ask again about an unchanged accepted order.
    change_schedule([slot_change(feeder, feeder.field, feeder.scheduled_start)])


def facet_feeder_duration_override_uses_the_proposed_end(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    final.scheduled_start = at(tournament, 11, 30)
    final.field = _free_field(tournament, feeders)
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


test_schedule_changes_resolve = scenario(
    "host_client",
    "stage",
    facets=[
        facet_resolve_short_notice_names_its_proposal_in_the_notice_and_confirms_only_shown_kinds
    ],
)
test_schedule_changes_resolve_planned_final_for_resolution = scenario(
    "host_client", "planned_final_for_resolution"
)
