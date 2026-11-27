"""#388 B4b: ranked options for a match that only fits by breaking a team's rest."""

import datetime

import pytest
from auditlog.models import LogEntry

from core.models import TeamEvent
from core.tests.factories import StageFactory, TeamFactory, UserFactory, make_event_block
from soccer.models import Match
from soccer.schedule import autoplace as scheduling
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.problems import BLOCKED_PERIOD, TEAM_REST
from soccer.schedule.report import UnplacedReason
from soccer.schedule.rest_resolution import rest_clashes
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from soccer.views.rest_clashes import rest_clashes_url

pytestmark = pytest.mark.django_db


def _rest(tournament, **flags):
    template = tournament.schedule_template
    template.rest_threshold_minutes = 25
    for name, value in flags.items():
        setattr(template, name, value)
    template.save()


def _url(stage):
    return rest_clashes_url(stage)


def _clash(tournament, league, *, window_end=datetime.time(9, 50)):
    """Team ``a`` plays 09:00 and has a second match that fits only at 09:25 or later, no rest."""
    slot_25(tournament)
    _rest(tournament)
    open_field(tournament, start=datetime.time(9), end=window_end)
    eligible_referee(league)
    stage = StageFactory(league=league)
    a = TeamFactory(league=league)
    pending_match(stage, sequence=1, home_team=a, away_team=TeamFactory(league=league))
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))
    scheduling.autoplace_stage(stage)  # places the first and leaves the second as TEAM_REST
    return stage, a, second


def test_lists_the_clash_with_options_and_places_nothing(tournament, league):
    stage, a, second = _clash(tournament, league)

    [clash] = rest_clashes(stage)

    assert clash.match == second
    assert clash.options and clash.options[0].recommended
    assert clash.options[0].start == at(tournament, 9, 25)
    assert [hit.team for hit in clash.options[0].hits] == [a]
    second.refresh_from_db()
    assert second.scheduled_start is None
    assert Match.objects.filter(stage=stage, scheduled_start__isnull=False).count() == 1


@pytest.mark.parametrize("room_for_rest", [False, True])
@pytest.mark.parametrize("winners_known", [False, True])
def test_knockout_final_can_offer_short_rest_without_preceding_its_feeders(
    tournament, league, room_for_rest, winners_known
):
    slot_25(tournament)
    _rest(tournament)
    end = datetime.time(10, 15) if room_for_rest else datetime.time(9, 50)
    fields = [open_field(tournament, end=end) for _ in range(2)]
    eligible_referee(league)
    stage = StageFactory(league=league, stage_type="single_elim")
    winners = [TeamFactory(league=league) for _ in range(2)]
    feeders = []
    for sequence, (field, winner) in enumerate(zip(fields, winners, strict=True), start=1):
        feeders.append(
            scheduled_match(
                stage,
                sequence=sequence,
                field=field,
                home_team=winner,
                away_team=TeamFactory(league=league),
            )
        )
    final = pending_match(
        stage,
        sequence=3,
        home_team=winners[0] if winners_known else None,
        away_team=winners[1] if winners_known else None,
        home_placeholder="" if winners_known else f"Winner of {feeders[0].code}",
        away_placeholder="" if winners_known else f"Winner of {feeders[1].code}",
    )

    report = scheduling.predict_autoplace(stage)

    if room_for_rest:
        assert report.unplaced == []
        assert report.placed[0].start == at(tournament, 9, 50)
        assert rest_clashes(stage) == []
    else:
        assert report.placed_count == 0
        [unplaced] = report.unplaced
        assert unplaced.match == final
        assert unplaced.reason is UnplacedReason.TEAM_REST
        [clash] = rest_clashes(stage)
        assert clash.match == final
        assert clash.options
        assert clash.options[0].start == at(tournament, 9, 25)
        feeder_end = max(m.scheduled_start + m.duration for m in feeders)
        assert all(option.start >= feeder_end for option in clash.options)
        if winners_known:
            assert {hit.team for hit in clash.options[0].hits} == set(winners)
        else:
            assert clash.options[0].hits == []
            assert "0 min of rest after the preceding matches" in clash.options[0].reasons
    final.refresh_from_db()
    assert final.scheduled_start is None


@pytest.mark.parametrize("final_minute", [0, 25, 50])
def test_unknown_feeder_keeps_rest_before_its_saved_final(
    host_client, tournament, league, final_minute
):
    slot_25(tournament)
    _rest(tournament, referees_per_match=0, rest_suggest_candidates=True)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    feeder = pending_match(stage, sequence=1, home_team=None, away_team=None)
    final = scheduled_match(
        stage,
        sequence=2,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {feeder.code}",
        field=field,
        start=at(tournament, 9, final_minute),
    )
    saved = (final.scheduled_start, final.field_id, final.version)

    report = scheduling.predict_autoplace(stage)
    clashes = rest_clashes(stage)

    if final_minute == 50:
        assert report.unplaced == [] and clashes == []
        assert report.placed[0].start == at(tournament, 9)
    elif final_minute == 0:
        assert report.placed == [] and clashes == []
        assert [u.reason for u in report.unplaced] == [UnplacedReason.NO_VALID_SLOT]
    else:
        assert [u.reason for u in report.unplaced] == [UnplacedReason.TEAM_REST]
        [clash] = clashes
        assert clash.match == feeder and clash.options
        assert all(o.start + feeder.duration <= final.scheduled_start for o in clash.options)
        option = clash.options[0]
        assert option.start == at(tournament, 9) and option.hits == []
        assert "0 min of rest before the following matches" in option.reasons
        response = host_client.post(_url(stage), _place_post(stage, feeder, option))
        assert response.status_code == 302
        feeder.refresh_from_db()
        assert feeder.scheduled_start == option.start
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved


@pytest.mark.parametrize(
    "window_start", [datetime.time(9), datetime.time(9, 25), datetime.time(10, 15)]
)
def test_unknown_feeder_rest_offer_reserves_the_untimed_path_to_the_final(
    host_client, tournament, league, window_start
):
    slot_25(tournament)
    _rest(tournament, referees_per_match=0)
    field = open_field(tournament, start=window_start)
    stage = StageFactory(league=league, stage_type="single_elim")
    quarterfinal = pending_match(stage, sequence=1, home_team=None, away_team=None)
    semifinal = pending_match(
        stage,
        sequence=2,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {quarterfinal.code}",
    )
    final = scheduled_match(
        stage,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {semifinal.code}",
        field=field,
        start=at(tournament, 10, 40),
    )
    saved = (final.scheduled_start, final.field_id, final.version)

    report = scheduling.predict_autoplace(stage)
    clashes = rest_clashes(stage)

    if window_start == datetime.time(9):
        assert report.unplaced == [] and clashes == []
        assert [p.start for p in report.placed] == [at(tournament, 9), at(tournament, 9, 50)]
    elif window_start == datetime.time(10, 15):
        assert report.placed == [] and clashes == []
        assert report.unplaced[0].reason is UnplacedReason.NO_VALID_SLOT
    else:
        assert report.unplaced[0].reason is UnplacedReason.TEAM_REST
        [clash] = clashes
        assert clash.match == quarterfinal and clash.options
        assert all(
            o.start + quarterfinal.duration + semifinal.duration <= final.scheduled_start
            for o in clash.options
        )
        option = clash.options[0]
        assert option.start == at(tournament, 9, 25)
        assert "25 min available for 50 min of rest before the following matches" in option.reasons
        assert (
            host_client.post(_url(stage), _place_post(stage, quarterfinal, option)).status_code
            == 302
        )
        semifinal.refresh_from_db()
        assert semifinal.scheduled_start is None  # this choice did not approve a future placement
        [remaining] = scheduling.predict_autoplace(stage).unplaced
        assert remaining.match == semifinal and remaining.reason is UnplacedReason.TEAM_REST
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved


def test_spread_evenly_ranks_the_team_with_fewest_back_to_back_first(tournament, league):
    slot_25(tournament)
    _rest(tournament, rest_spread_evenly=True, rest_suggest_candidates=True)
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(12))
    eligible_referee(league)
    stage = StageFactory(league=league)
    busy, calm = (TeamFactory(league=league) for _ in range(2))
    other_field = open_field(tournament, start=datetime.time(9), end=datetime.time(12))
    # ``busy`` already plays three in a row; ``calm`` has one match at 09:50-10:15.
    for sequence, (hour, minute) in enumerate(((9, 0), (9, 25), (9, 50)), start=1):
        scheduled_match(
            stage,
            sequence=sequence,
            start=at(tournament, hour, minute),
            field=field,
            home_team=busy,
            away_team=TeamFactory(league=league),
        )
    scheduled_match(
        stage,
        sequence=4,
        start=at(tournament, 10, 15),
        field=other_field,
        home_team=calm,
        away_team=TeamFactory(league=league),
    )
    # busy and calm meet: free fields leave only slots next to one of their matches.
    match = pending_match(stage, sequence=9, home_team=busy, away_team=calm)
    state = _build_preload(stage)
    from soccer.schedule.rest_resolution import _options_for, _standing_lookup

    options = _options_for(
        match, state, tournament.schedule_template, _standing_lookup(stage), 1, None
    )

    assert options
    counts = [max(h.back_to_back for h in o.hits) for o in options]
    assert counts == sorted(counts)  # the fewest back-to-back first
    assert options[0].recommended and not any(o.recommended for o in options[1:])


def _multi(tournament, league):
    """Team ``a`` plays at 09:00 and 10:15; every free slot on the field touches one of them."""
    slot_25(tournament)
    _rest(tournament)
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(11, 5))
    eligible_referee(league)
    stage = StageFactory(league=league)
    a = TeamFactory(league=league)
    for sequence, (hour, minute) in enumerate(((9, 0), (10, 15)), start=1):
        scheduled_match(
            stage,
            sequence=sequence,
            start=at(tournament, hour, minute),
            field=field,
            home_team=a,
            away_team=TeamFactory(league=league),
        )
    return stage, a, pending_match(stage, sequence=9, home_team=a)


def test_suggestions_list_several_slots_ranked_earliest_first_on_a_tie(tournament, league):
    stage, _a, _match = _multi(tournament, league)
    options = rest_clashes(stage)[0].options
    assert [o.start for o in options] == [
        at(tournament, 9, 25),
        at(tournament, 9, 50),
        at(tournament, 10, 40),
    ]
    # 9:25 and 9:50 each touch one match; so does 10:40: the first one is the best.
    assert [o.recommended for o in options] == [True, False, False]


def test_without_suggestions_only_the_earliest_option_is_listed(tournament, league):
    stage, _a, _match = _multi(tournament, league)
    _rest(tournament, rest_suggest_candidates=False)
    [clash] = rest_clashes(stage)
    assert len(clash.options) == 1


def test_confirming_places_the_match_and_logs_the_accepted_rest(client, host, tournament, league):
    stage, _a, second = _clash(tournament, league)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    client.force_login(host)

    page = client.get(_url(stage))
    assert page.status_code == 200 and b"Schedule it anyway" in page.content

    response = client.post(
        _url(stage),
        {
            "match": second.pk,
            "version": second.version,
            "start": option.start.isoformat(),
            "field": option.field.pk,
            "confirm": "1",
        },
    )

    assert response.status_code == 302
    second.refresh_from_db()
    assert second.scheduled_start == option.start
    entry = LogEntry.objects.filter(object_pk=str(second.pk)).latest("timestamp")
    assert "confirmed_team_rest" in entry.changes


def test_nothing_is_placed_without_the_confirmation(client, host, tournament, league):
    stage, _a, second = _clash(tournament, league)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    client.force_login(host)

    response = client.post(
        _url(stage),
        {
            "match": second.pk,
            "version": second.version,
            "start": option.start.isoformat(),
            "field": option.field.pk,
        },
    )

    assert response.status_code == 200 and b"Nothing was scheduled" in response.content
    second.refresh_from_db()
    assert second.scheduled_start is None


def test_short_notice_on_an_offered_rest_option_can_be_confirmed(
    client, host, tournament, league, monkeypatch
):
    from soccer.schedule import changes as schedule_changes

    stage, _, second = _clash(tournament, league)
    option = rest_clashes(stage)[0].options[0]
    monkeypatch.setattr(
        schedule_changes.timezone, "now", lambda: option.start - datetime.timedelta(minutes=10)
    )
    client.force_login(host)
    body = {
        "match": second.pk,
        "version": second.version,
        "start": option.start.isoformat(),
        "field": option.field.pk,
        "confirm": "1",
    }

    refused = client.post(_url(stage), body)

    assert refused.status_code == 400
    assert b'name="confirm_kinds" value="short_notice"' in refused.content
    second.refresh_from_db()
    assert second.scheduled_start is None
    accepted = client.post(
        _url(stage), {**body, "confirm_blocked": "1", "confirm_kinds": ["short_notice"]}
    )
    assert accepted.status_code == 302
    second.refresh_from_db()
    assert second.scheduled_start == option.start


def test_a_stale_version_is_refused(client, host, tournament, league):
    stage, _, second = _clash(tournament, league)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    client.force_login(host)
    response = client.post(
        _url(stage),
        {
            "match": second.pk,
            "version": second.version + 5,
            "start": option.start.isoformat(),
            "field": option.field.pk,
            "confirm": "1",
        },
    )
    assert response.status_code == 409
    second.refresh_from_db()
    assert second.scheduled_start is None


def test_accepting_a_rest_clash_does_not_wave_a_blocked_period(tournament, stage):
    slot_25(tournament)
    _rest(tournament)
    field = open_field(tournament)
    team = scheduled_match(stage, start=at(tournament, 9), field=field).home_team
    match = pending_match(stage, home_team=team)
    make_event_block(
        tournament=tournament,
        name="Ceremony",
        date=tournament.start_date,
        starts_at=datetime.time(9, 25),
        ends_at=datetime.time(9, 50),
        kind=TeamEvent.Kind.BLOCKED,
        grid_after="restart",
    )
    change = ScheduleChange(match, match.version, at(tournament, 9, 25), field)

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change], accepted_problems={(match.pk, TEAM_REST)})
    assert caught.value.needs_confirm and "Avoid calendar item" in caught.value.errors[0]
    assert "dangerously close" not in " ".join(caught.value.errors)

    change_schedule([change], accepted_problems={(match.pk, TEAM_REST), (match.pk, BLOCKED_PERIOD)})
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)


def test_the_page_shows_schedule_problems_from_the_scan(client, host, tournament, stage):
    slot_25(tournament)
    _rest(tournament)
    field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 9, 25), field=field, home_team=first.home_team)
    client.force_login(host)

    page = client.get(_url(stage))

    assert b'data-problem="team_rest"' in page.content


def test_a_viewer_without_schedule_edit_is_refused(client, tournament, stage):
    client.force_login(UserFactory())
    assert client.get(_url(stage)).status_code in (403, 404)
    assert client.post(_url(stage), {}).status_code in (403, 404)


def _place_post(stage, second, option, **extra):
    return {
        "match": second.pk,
        "version": second.version,
        "start": option.start.isoformat(),
        "field": option.field.pk,
        "confirm": "1",
        **extra,
    }


def test_v1_10_the_placement_keeps_referees_and_does_not_pin_the_ones_it_adds(
    client, host, tournament, league
):
    from soccer.models import MatchReferee

    stage, _a, second = _clash(tournament, league)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    client.force_login(host)

    assert client.post(_url(stage), _place_post(stage, second, option)).status_code == 302

    rows = MatchReferee.objects.filter(match=second)
    assert rows.count() == 1 and not rows.get().pinned  # a machine pick, so re-plan may move it


def test_v1_10_a_referee_already_on_the_match_is_kept_and_stays_pinned(
    client, host, tournament, league
):
    from soccer.models import MatchReferee
    from soccer.referees.assignments import assign_referee

    stage, _a, second = _clash(tournament, league)
    chosen = eligible_referee(league, person__last_name="Chosen")
    assign_referee(second, chosen)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    second.refresh_from_db()
    client.force_login(host)

    assert client.post(_url(stage), _place_post(stage, second, option)).status_code == 302

    [row] = MatchReferee.objects.filter(match=second)
    assert row.referee == chosen and row.pinned


def test_v1_10_a_slot_that_was_not_offered_is_refused(client, host, tournament, league):
    stage, _a, second = _clash(tournament, league)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    client.force_login(host)
    forged = _place_post(stage, second, option, start=at(tournament, 9, 5).isoformat())

    response = client.post(_url(stage), forged)

    assert response.status_code == 409
    second.refresh_from_db()
    assert second.scheduled_start is None


def test_v1_22_the_page_renders_without_a_schedule_template(client, host, tournament, stage):
    from soccer.models import ScheduleTemplate
    from tests.audit_guard import unlogged_writes

    with unlogged_writes("test data: a tournament without a schedule template"):
        ScheduleTemplate.objects.filter(tournament=tournament).delete()
    client.force_login(host)

    response = client.get(_url(stage))

    assert response.status_code == 200


def test_v1_10_a_kept_referee_unavailable_at_the_new_slot_does_not_block_it(
    client, host, tournament, league
):
    from soccer.models import MatchReferee
    from soccer.referees.assignments import assign_referee

    stage, _a, second = _clash(tournament, league)
    away = eligible_referee(league, person__last_name="Early", ends_at=at(tournament, 9, 10))
    assign_referee(second, away)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    second.refresh_from_db()
    client.force_login(host)

    response = client.post(_url(stage), _place_post(stage, second, option), follow=True)

    second.refresh_from_db()
    assert second.scheduled_start == option.start
    assert MatchReferee.objects.filter(match=second, referee=away).exists()
    texts = [str(m) for m in response.context["messages"]]
    assert any("is not available at this time" in t and "Early" in t for t in texts)
