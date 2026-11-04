"""Event blocks in auto-place, the slot grid and the manual editor (#388 B3)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, make_event_block
from soccer.grid import Block, Grid
from soccer.models import Match
from soccer.schedule_changes import OFF_GRID, ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule_problems import BLOCKED_PERIOD, TEAM_REST
from soccer.scheduling import autoplace_stage
from soccer.tests.scheduling_helpers import (
    at,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

T = datetime.time
MIN = datetime.timedelta(minutes=1)
UTC = datetime.UTC


def _dt(hour, minute=0):
    return datetime.datetime(2026, 11, 28, hour, minute, tzinfo=UTC)


def block(tournament, start, end, **kwargs):
    defaults = {"name": "Ceremony", "kind": "blocked", "grid_after": "restart"}
    if kwargs.get("kind", "blocked") != "blocked":
        defaults["grid_after"] = ""
    defaults.update(date=tournament.start_date, starts_at=start, ends_at=end)
    return make_event_block(tournament=tournament, **{**defaults, **kwargs})


def starts(*matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


def place(stage, n):
    matches = [pending_match(stage, duration=None) for _ in range(n)]
    autoplace_stage(stage, n_referees_per_match=0)
    return matches


# --- the grid around a block ---------------------------------------------------------


def _grid(grid_after, custom=None):
    ceremony = Block("Ceremony", None, _dt(10), _dt(10, 30), grid_after, custom and _dt(*custom))
    return Grid(_dt(9), 40 * MIN, (ceremony,))


@pytest.mark.parametrize(
    ("grid_after", "custom", "first_after_block", "then"),
    [
        ("restart", None, _dt(10, 30), _dt(11, 10)),
        ("keep", None, _dt(11, 0), _dt(11, 40)),
        ("custom", (10, 45), _dt(10, 45), _dt(11, 25)),
    ],
)
def test_grid_after_a_block(grid_after, custom, first_after_block, then):
    grid = _grid(grid_after, custom)
    assert grid.snap_up(_dt(9, 1)) == _dt(9, 40)  # before the block nothing changes
    assert grid.snap_up(_dt(10, 30)) == first_after_block
    assert grid.snap_up(first_after_block + MIN) == then


def test_a_custom_start_between_the_end_and_the_first_point():
    assert _grid("custom", (10, 45)).snap_up(_dt(10, 31)) == _dt(10, 45)


# --- auto-place ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("grid_after", "custom", "expected"),
    [
        ("restart", None, [(9, 0), (9, 40), (10, 50), (11, 30), (12, 10)]),
        ("keep", None, [(9, 0), (9, 40), (11, 0), (11, 40), (12, 20)]),
        ("custom", (11, 15), [(9, 0), (9, 40), (11, 15), (11, 55), (12, 35)]),
    ],
)
def test_restart_keep_and_custom_give_the_expected_grid(
    tournament, league, stage, grid_after, custom, expected
):
    open_field(tournament, end=T(13, 30))
    block(
        tournament,
        T(10, 20),
        T(10, 50),
        grid_after=grid_after,
        custom_start=T(*custom) if custom else None,
    )
    matches = place(stage, 5)
    assert starts(*matches) == [at(tournament, *hm) for hm in expected]


def test_auto_place_never_overlaps_a_blocked_period(tournament, league, stage):
    open_field(tournament, end=T(16))
    open_field(tournament, end=T(16))
    block(tournament, T(9, 30), T(10, 15))
    block(tournament, T(11, 0), T(11, 20), name="Photo", grid_after="keep")
    matches = place(stage, 10)
    blocked = [
        (at(tournament, 9, 30), at(tournament, 10, 15)),
        (at(tournament, 11), at(tournament, 11, 20)),
    ]
    for start in starts(*matches):
        assert start is not None
        end = start + datetime.timedelta(minutes=40)
        assert all(end <= b_start or start >= b_end for b_start, b_end in blocked), start


def test_global_blocks_apply_to_every_league_and_league_blocks_only_to_theirs(
    tournament, league, stage
):
    other_stage = StageFactory(league=LeagueFactory(tournament=tournament))
    open_field(tournament)
    block(tournament, T(9), T(9, 45), name="Mine only", league=league)

    (mine,) = place(stage, 1)
    (theirs,) = place(other_stage, 1)

    assert starts(mine) == [at(tournament, 9, 45)]
    assert starts(theirs) == [at(tournament, 9)]  # the block is not theirs


def test_a_global_block_applies_to_every_league(tournament, league, stage):
    other_stage = StageFactory(league=LeagueFactory(tournament=tournament))
    open_field(tournament)
    open_field(tournament)
    block(tournament, T(9), T(9, 45))
    (first,) = place(stage, 1)
    (second,) = place(other_stage, 1)
    assert starts(first) == [at(tournament, 9, 45)]
    assert starts(second) == [at(tournament, 9, 45)]  # second table, same restart


def test_an_info_block_does_not_stop_placement(tournament, league, stage):
    open_field(tournament)
    block(tournament, T(9), T(10), kind="info")
    (match,) = place(stage, 1)
    assert starts(match) == [at(tournament, 9)]


def test_a_lunch_block_is_avoided_but_never_stops_placement(tournament, league, stage):
    # W-4: lunch 09:00-10:00 is a warning event. The first pass keeps matches out of it, so the
    # match goes to the first grid point after it (10:20 on the 40-minute grid).
    open_field(tournament)
    block(tournament, T(9), T(10), kind="lunch")
    (match,) = place(stage, 1)
    assert starts(match) == [at(tournament, 10, 20)]


def test_matches_do_not_fill_a_lunch_block_while_other_slots_exist(tournament, league, stage):
    # W-4: several matches on several fields; none may start inside the lunch window.
    for _ in range(3):
        open_field(tournament, end=T(13))
    block(tournament, T(9, 40), T(10, 20), kind="lunch")
    matches = place(stage, 7)
    window = (at(tournament, 9, 40), at(tournament, 10, 20))
    for start in starts(*matches):
        end = start + datetime.timedelta(minutes=40)
        assert end <= window[0] or start >= window[1], start


def test_a_lunch_block_does_not_move_a_match_that_cannot_avoid_it(tournament, league, stage):
    open_field(tournament, start=T(9), end=T(9, 40))
    block(tournament, T(9), T(9, 40), kind="lunch")
    (match,) = place(stage, 1)
    assert starts(match) == [at(tournament, 9)]


def test_a_block_on_another_day_does_not_move_this_day(tournament, league, stage):
    open_field(tournament)
    block(tournament, T(9), T(9, 45), date=tournament.start_date + datetime.timedelta(days=1))
    (match,) = place(stage, 1)
    assert starts(match) == [at(tournament, 9)]


def test_changing_grid_after_later_moves_nothing(tournament, league, stage):
    open_field(tournament, end=T(13, 30))
    ceremony = block(tournament, T(10, 20), T(10, 50))
    matches = place(stage, 4)
    before = starts(*matches)
    versions = [Match.objects.get(pk=m.pk).version for m in matches]
    ceremony.grid_after = "keep"
    ceremony.save()
    assert starts(*matches) == before
    assert [Match.objects.get(pk=m.pk).version for m in matches] == versions


def test_a_block_with_no_room_left_leaves_the_match_unplaced(tournament, league, stage):
    open_field(tournament, end=T(10))
    block(tournament, T(9), T(9, 30))
    (match,) = place(stage, 1)
    assert starts(match) == [None]


# --- the manual editor warns and lets the host confirm -------------------------------


def _move(match, field, hour, minute=0):
    return ScheduleChange(
        match, match.version, at(match.stage.league.tournament, hour, minute), field
    )


def test_manual_move_into_a_blocked_period_needs_confirmation(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    block(tournament, T(9), T(9, 45))

    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, field, 9, 30)], persist=False)
    assert error.value.needs_confirm
    assert "Ceremony (09:00-09:45)" in error.value.errors[0]
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 12)


def test_restaffing_a_match_already_in_a_blocked_period_needs_no_confirmation(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 9, 30))
    block(tournament, T(9), T(9, 45))  # the match was placed there before the block existed

    change_schedule([_move(match, field, 9, 30)])  # same start, same length

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)


def test_a_changed_slot_length_in_a_blocked_period_still_asks(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 9, 30))
    block(tournament, T(9), T(9, 45))
    change = ScheduleChange(match, match.version, at(tournament, 9, 30), field, None, 20 * MIN)

    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([change])

    assert error.value.needs_confirm and "Ceremony" in error.value.errors[0]


def test_placing_a_pending_match_into_a_blocked_period_still_asks(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    block(tournament, T(9), T(9, 45))

    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, field, 9, 30)])

    assert error.value.needs_confirm


def test_confirmed_move_is_saved_and_logged(stage, host):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    block(tournament, T(9), T(9, 45))

    change_schedule([_move(match, field, 9, 30)], actor=host, confirmed_kinds={BLOCKED_PERIOD})

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)
    entry = LogEntry.objects.filter(object_pk=str(match.pk), actor=host).latest("pk")
    assert entry.changes_dict["confirmed_blocked_period"][1] == "Ceremony (09:00-09:45)"


def test_other_conflicts_are_not_waved_through_by_the_confirmation(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    scheduled_match(StageFactory(league=stage.league), field=field, start=at(tournament, 9, 30))
    block(tournament, T(9), T(9, 45))
    with pytest.raises(ScheduleChangeError) as error:
        change_schedule([_move(match, field, 9, 30)], confirmed_kinds={BLOCKED_PERIOD})
    assert not error.value.needs_confirm  # a real field clash stays refused


@pytest.mark.parametrize("scope", ["info", "other-league"])
def test_blocks_that_do_not_apply_do_not_ask(stage, scope):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    if scope == "info":
        block(tournament, T(9), T(9, 45), kind="info")
    else:
        block(tournament, T(9), T(9, 45), league=LeagueFactory(tournament=tournament))
    change_schedule([_move(match, field, 9, 30)])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)


def test_match_editor_asks_then_confirms(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 12))
    block(tournament, T(9), T(9, 45))
    url = reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "code": match.code})
    data = {
        "version": match.version,
        "scheduled_start": at(tournament, 9, 30).strftime("%Y-%m-%dT%H:%M"),
        "field": field.pk,
    }
    response = host_client.post(url, data)
    assert response.status_code == 400
    assert b"during a blocked period" in response.content
    assert b"Place it anyway" in response.content
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 12)

    # The form carries the kinds it showed (the blocked period, and the off-grid time).
    shown = response.context["schedule_confirm_kinds"]
    assert BLOCKED_PERIOD in shown
    response = host_client.post(url, {**data, "confirm_blocked": "1", "confirm_kinds": shown})
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)


def test_batch_shift_asks_then_confirms(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field, start=at(tournament, 10))
    block(tournament, T(9), T(9, 45))
    url = reverse(
        "soccer:stage_schedule",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    data = {"matches": [match.pk], f"version_{match.pk}": match.version, "minutes": "-30"}
    response = host_client.post(url, data)
    assert response.status_code == 400
    assert b"Shift them anyway" in response.content
    assert (
        host_client.post(
            url, {**data, "confirm_blocked": "1", "confirm_kinds": [BLOCKED_PERIOD]}
        ).status_code
        == 302
    )
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 30)


def _shift_url(stage):
    return reverse(
        "soccer:stage_schedule",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def test_a_shift_that_lands_off_the_five_minute_grid_asks_then_confirms_and_logs(
    host_client, stage
):
    tournament = stage.league.tournament
    field = open_field(tournament)
    first = scheduled_match(stage, field=field, start=at(tournament, 9))
    second = scheduled_match(stage, field=field, start=at(tournament, 10))
    data = {
        "matches": [first.pk, second.pk],
        f"version_{first.pk}": first.version,
        f"version_{second.pk}": second.version,
        "minutes": "7",
    }

    response = host_client.post(_shift_url(stage), data)

    assert response.status_code == 400 and response.context["schedule_needs_confirm"]
    assert b"is not on the 5-minute grid" in response.content
    first.refresh_from_db()
    assert first.scheduled_start == at(tournament, 9)  # nothing moved

    confirm = {"confirm_blocked": "1", "confirm_kinds": [OFF_GRID]}
    assert host_client.post(_shift_url(stage), {**data, **confirm}).status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.scheduled_start == at(tournament, 9, 7)
    assert second.scheduled_start == at(tournament, 10, 7)
    entry = LogEntry.objects.filter(object_pk=str(first.pk), action=LogEntry.Action.UPDATE).latest(
        "pk"
    )
    assert "confirmed_off_grid" in entry.changes


def test_a_shift_that_stays_on_the_five_minute_grid_does_not_ask(host_client, stage):
    tournament = stage.league.tournament
    match = scheduled_match(stage, field=open_field(tournament), start=at(tournament, 9))
    data = {"matches": [match.pk], f"version_{match.pk}": match.version, "minutes": "10"}

    assert host_client.post(_shift_url(stage), data).status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 10)


# --- a confirmation covers only the warning kinds the host was shown (U019) ------------------


def _rest_and_block_setup(stage):
    """A match whose 09:25 slot breaks a team's rest, and a blocked period at 15:00."""
    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament, end=T(17))
    team = scheduled_match(stage, start=at(tournament, 9), field=field).home_team
    match = pending_match(stage, home_team=team)
    block(tournament, T(15), T(16), name="Awards")
    return tournament, field, match


def test_a_rest_confirmation_does_not_cover_a_blocked_period_it_never_showed(stage):
    tournament, field, match = _rest_and_block_setup(stage)

    with pytest.raises(ScheduleChangeError) as asked:
        change_schedule([_move(match, field, 9, 25)])
    assert asked.value.confirm_kinds == {TEAM_REST}

    # The host confirmed the rest warning, then moved the match into the Awards block.
    with pytest.raises(ScheduleChangeError) as again:
        change_schedule([_move(match, field, 15)], confirmed_kinds={TEAM_REST})
    assert again.value.needs_confirm
    assert "blocked period" in again.value.errors[0]
    assert again.value.confirm_kinds == {TEAM_REST, BLOCKED_PERIOD}
    match.refresh_from_db()
    assert match.scheduled_start is None

    change_schedule([_move(match, field, 15)], confirmed_kinds={BLOCKED_PERIOD})
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 15)


def test_the_match_editor_asks_again_when_the_edit_adds_a_warning_kind(host_client, stage):
    tournament, field, match = _rest_and_block_setup(stage)
    url = reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "code": match.code})

    def post(hour, minute, **extra):
        return host_client.post(
            url,
            {
                "version": match.version,
                "scheduled_start": at(tournament, hour, minute).strftime("%Y-%m-%dT%H:%M"),
                "field": field.pk,
                **extra,
            },
        )

    first = post(9, 25)
    assert first.status_code == 400 and b"dangerously close" in first.content
    assert b'name="confirm_kinds" value="team_rest"' in first.content

    # Confirm the rest warning, but change the time to 15:00 (Awards) first.
    second = post(15, 0, confirm_blocked="1", confirm_kinds=[TEAM_REST])
    assert second.status_code == 400
    assert b"during a blocked period" in second.content
    assert b'name="confirm_kinds" value="blocked_period"' in second.content
    match.refresh_from_db()
    assert match.scheduled_start is None

    # A bare confirmation (no kinds carried) accepts nothing.
    assert post(15, 0, confirm_blocked="1").status_code == 400

    # Confirming with the kinds the form then showed goes through.
    third = post(15, 0, confirm_blocked="1", confirm_kinds=second.context["schedule_confirm_kinds"])
    assert third.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 15)


def test_the_stage_board_shift_also_asks_again_for_an_unseen_kind(host_client, stage):
    tournament, field, match = _rest_and_block_setup(stage)
    match.scheduled_start, match.field = at(tournament, 9, 50), field
    with unlogged_writes("test data: place the match"):
        match.save()
    match.refresh_from_db()
    url = reverse(
        "soccer:stage_schedule",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    data = {"matches": [match.pk], f"version_{match.pk}": match.version}
    # -25 minutes: 09:25, directly after the team's other match (a rest warning).
    asked = host_client.post(url, {**data, "minutes": "-25"})
    assert b"dangerously close" in asked.content
    assert b'name="confirm_kinds" value="team_rest"' in asked.content
    # Confirmed for rest, but a different shift lands in the blocked period.
    shift = (at(tournament, 15) - match.scheduled_start).total_seconds() // 60
    again = host_client.post(
        url,
        {**data, "minutes": str(int(shift)), "confirm_blocked": "1", "confirm_kinds": [TEAM_REST]},
    )
    assert again.status_code == 400 and b"during a blocked period" in again.content
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 50)
