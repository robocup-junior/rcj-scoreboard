"""#388 B4b: ranked options for a match that only fits by breaking a team's rest."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import TeamEvent
from core.tests.factories import StageFactory, TeamFactory, make_event_block
from soccer.models import Match
from soccer.schedule import autoplace as scheduling
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.problems import BLOCKED_PERIOD, TEAM_REST
from soccer.schedule.report import UnplacedReason
from soccer.schedule.rest_resolution import rest_clashes
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)

pytestmark = pytest.mark.django_db


def _rest(tournament, **flags):
    template = tournament.schedule_template
    template.rest_threshold_minutes = 25
    for name, value in flags.items():
        setattr(template, name, value)
    template.save()


def _url(stage):
    league = stage.league
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    return reverse("soccer:stage_rest_clashes", kwargs=kwargs)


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


def _lists_the_clash_with_options_and_places_nothing(tournament, clash_world):
    stage, a, second = clash_world

    [clash] = rest_clashes(stage)

    assert clash.match == second
    assert clash.options and clash.options[0].recommended
    assert clash.options[0].start == at(tournament, 9, 25)
    assert [hit.team for hit in clash.options[0].hits] == [a]
    second.refresh_from_db()
    assert second.scheduled_start is None
    assert Match.objects.filter(stage=stage, scheduled_start__isnull=False).count() == 1


def _knockout_final_can_offer_short_rest_without_preceding_its_feeders(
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


def _unknown_feeder_keeps_rest_before_its_saved_final(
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


def _unknown_feeder_rest_offer_reserves_the_untimed_path_to_the_final(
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


def _spread_evenly_ranks_the_team_with_fewest_back_to_back_first(tournament, league):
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


def _suggestions_list_several_slots_ranked_earliest_first_on_a_tie(tournament, league):
    stage, _a, _match = _multi(tournament, league)
    options = rest_clashes(stage)[0].options
    assert [o.start for o in options] == [
        at(tournament, 9, 25),
        at(tournament, 9, 50),
        at(tournament, 10, 40),
    ]
    # 9:25 and 9:50 each touch one match; so does 10:40: the first one is the best.
    assert [o.recommended for o in options] == [True, False, False]
    # Without suggestions only the earliest option is listed.
    _rest(stage.league.tournament, rest_suggest_candidates=False)
    [clash] = rest_clashes(stage)
    assert len(clash.options) == 1


def _confirming_places_the_match_and_logs_the_accepted_rest(client, host, tournament, clash_world):
    stage, _a, second = clash_world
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
    from soccer.models import MatchReferee

    rows = MatchReferee.objects.filter(match=second)
    assert rows.count() == 1 and not rows.get().pinned  # a machine pick, so re-plan may move it


def _a_refused_placement_leaves_the_match_unplaced(client, host, tournament, clash_world):
    stage, _a, second = clash_world
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    client.force_login(host)

    unconfirmed = _place_post(stage, second, option)
    del unconfirmed["confirm"]
    response = client.post(_url(stage), unconfirmed)
    assert response.status_code == 200 and b"Nothing was scheduled" in response.content

    stale = client.post(_url(stage), _place_post(stage, second, option, version=second.version + 5))
    assert stale.status_code == 409

    for field, status in (("match", 404), ("field", 400)):
        bad_id = client.post(_url(stage), _place_post(stage, second, option, **{field: "x"}))
        assert bad_id.status_code == status, field

    # A slot the page never offered is refused too.
    forged = client.post(
        _url(stage), _place_post(stage, second, option, start=at(tournament, 9, 5).isoformat())
    )
    assert forged.status_code == 409
    second.refresh_from_db()
    assert second.scheduled_start is None


def _short_notice_on_an_offered_rest_option_can_be_confirmed(
    client, host, tournament, monkeypatch, clash_world
):
    from soccer.schedule import changes as schedule_changes

    stage, _, second = clash_world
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


def _accepting_a_rest_clash_does_not_wave_a_blocked_period(tournament, stage):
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


def _place_post(stage, second, option, **extra):
    return {
        "match": second.pk,
        "version": second.version,
        "start": option.start.isoformat(),
        "field": option.field.pk,
        "confirm": "1",
        **extra,
    }


def _v1_10_a_referee_already_on_the_match_is_kept_and_stays_pinned(
    client, host, tournament, league, clash_world
):
    from soccer.models import MatchReferee
    from soccer.referees.assignments import assign_referee

    stage, _a, second = clash_world
    chosen = eligible_referee(league, person__last_name="Chosen")
    assign_referee(second, chosen)
    [clash] = rest_clashes(stage)
    option = clash.options[0]
    second.refresh_from_db()
    client.force_login(host)

    assert client.post(_url(stage), _place_post(stage, second, option)).status_code == 302

    [row] = MatchReferee.objects.filter(match=second)
    assert row.referee == chosen and row.pinned


def _v1_10_a_kept_referee_unavailable_at_the_new_slot_does_not_block_it(
    client, host, tournament, league, clash_world
):
    from soccer.models import MatchReferee
    from soccer.referees.assignments import assign_referee

    stage, _a, second = clash_world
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


def test_rest_resolution(tournament, league, client, host, host_client, stage, monkeypatch):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            Group(
                "clash_world",
                [
                    _lists_the_clash_with_options_and_places_nothing,
                    _confirming_places_the_match_and_logs_the_accepted_rest,
                    _a_refused_placement_leaves_the_match_unplaced,
                    _short_notice_on_an_offered_rest_option_can_be_confirmed,
                    _v1_10_a_referee_already_on_the_match_is_kept_and_stays_pinned,
                    _v1_10_a_kept_referee_unavailable_at_the_new_slot_does_not_block_it,
                ],
            ),
            (
                _knockout_final_can_offer_short_rest_without_preceding_its_feeders,
                {"room_for_rest": False, "winners_known": False},
            ),
            (
                _knockout_final_can_offer_short_rest_without_preceding_its_feeders,
                {"room_for_rest": False, "winners_known": True},
            ),
            (
                _knockout_final_can_offer_short_rest_without_preceding_its_feeders,
                {"room_for_rest": True, "winners_known": False},
            ),
            *[
                (_unknown_feeder_keeps_rest_before_its_saved_final, {"final_minute": m})
                for m in (25, 50)
            ],
            *[
                (
                    _unknown_feeder_rest_offer_reserves_the_untimed_path_to_the_final,
                    {"window_start": t},
                )
                for t in (datetime.time(9), datetime.time(9, 25))
            ],
            _spread_evenly_ranks_the_team_with_fewest_back_to_back_first,
            _suggestions_list_several_slots_ranked_earliest_first_on_a_tie,
            _accepting_a_rest_clash_does_not_wave_a_blocked_period,
        ],
        tournament=tournament,
        league=league,
        client=client,
        host=host,
        host_client=host_client,
        stage=stage,
        monkeypatch=monkeypatch,
        lazy={"clash_world": _clash},
    )
