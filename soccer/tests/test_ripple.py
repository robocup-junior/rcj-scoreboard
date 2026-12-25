"""The ripple of a shift: "shift these too", "leave flagged", stale previews, audit."""

import datetime
import time

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from soccer.models import Match
from soccer.schedule import ripple
from soccer.schedule import warnings as registry
from soccer.schedule.problems import FIELD_OVERLAP, detect
from soccer.tests.calendar_moves_helpers import api, post, run_variants, shift_body
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.ripple_helpers import chain as make_chain
from soccer.tests.ripple_helpers import versions
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    scheduled_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _shift(client, stage, matches, minutes, **extra):
    url = api("calendar_shift", stage.league.tournament)
    return post(client, url, shift_body(None, matches, minutes, **extra))


def _confirmed(asked):
    j = asked.json()
    return {"shift": True, "strong": j["strong"], "published": True, "token": j["token"]}


def _starts(*matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


def _apply_anyway(client, stage, matches, minutes):
    """Shift ``matches`` and confirm what the calendar asks."""
    asked = _shift(client, stage, matches, minutes)
    assert asked.status_code == 409 and asked.json()["needs_confirm"]
    done = _shift(client, stage, matches, minutes, confirm=_confirmed(asked))
    assert done.status_code == 200, done.content


def _apply_moves_everything_and_logs_one_entry_per_moved_match(host_client, stage, chain):
    selection, result = ripple.expand(stage, versions(chain[:1]), 25)
    # "Shift these too" keeps adding until nothing new is pulled in.
    assert set(selection) == {m.pk for m in chain}
    assert result.collisions == []

    _apply_anyway(host_client, stage, chain, 25)

    for index, match in enumerate(chain):
        match.refresh_from_db()
        assert match.scheduled_start == at(stage.league.tournament, 9) + datetime.timedelta(
            minutes=25 * (index + 1)
        )
        entries = [
            e
            for e in LogEntry.objects.filter(object_pk=str(match.pk), action=LogEntry.Action.UPDATE)
            if "scheduled_start" in e.changes
        ]
        assert len(entries) == 1  # one audit entry per moved match
    assert detect(stage.league.tournament) == []


def _leave_flagged_applies_and_shows_in_the_schedule_scan(host_client, stage, chain):
    tournament = stage.league.tournament
    # Leaving a problem flagged needs the confirmation; a forged token moves nothing either.
    asked = _shift(host_client, stage, chain[:1], 25)
    forged = {**_confirmed(asked), "token": "nope"}
    refused = _shift(host_client, stage, chain[:1], 25, confirm=forged)
    assert asked.status_code == 409 and refused.status_code != 200
    assert _starts(chain[0]) == [at(tournament, 9)]

    _apply_anyway(host_client, stage, chain[:1], 25)

    assert _starts(chain[0]) == [at(tournament, 9, 25)]
    kinds = {(p.kind, p.match.pk) for p in detect(tournament)}
    assert (FIELD_OVERLAP, chain[0].pk) in kinds or (FIELD_OVERLAP, chain[1].pk) in kinds
    assert [
        e
        for e in LogEntry.objects.filter(object_pk=str(chain[0].pk))
        if "accepted_problems" in e.changes
    ]


def _an_off_grid_shift_is_previewed_and_confirmed_when_applied(host_client, stage, chain):
    preview = _shift(host_client, stage, chain[:1], 5, preview=True).json()
    assert registry.OFF_GRID in {row["kind"] for row in preview["collisions"]}

    _apply_anyway(host_client, stage, chain[:1], 5)

    assert _starts(chain[0]) == [at(stage.league.tournament, 9, 5)]
    entry = LogEntry.objects.filter(
        object_pk=str(chain[0].pk), action=LogEntry.Action.UPDATE
    ).latest("pk")
    assert "confirmed_off_grid" in entry.changes


# --- calendar items in the ripple ----------------------------------------------------------


def _event(tournament, **kwargs):
    from core.tests.factories import make_event_block

    kwargs.setdefault("date", tournament.start_date)
    return make_event_block(tournament=tournament, **kwargs)


def _event_rows(result):
    return [c for c in result.collisions if c.kind == "team_event_overlap"]


def _a_ripple_into_lunch_warns_amber_and_confirming_applies_it(host_client, stage, chain):
    tournament = stage.league.tournament
    _event(
        tournament,
        kind="lunch",
        name="Lunch",
        starts_at=datetime.time(9, 25),
        ends_at=datetime.time(9, 50),
    )
    result = ripple.preview(stage, versions(chain[2:]), 0)  # nothing moves: no overlap with 09:50
    assert _event_rows(result) == []
    rows = _shift(host_client, stage, chain[:1], 25, preview=True).json()["collisions"]
    (row,) = [r for r in rows if r["kind"] == registry.TEAM_EVENT_OVERLAP]
    assert row["message"].startswith("this overlaps a calendar item: Lunch")
    assert row["level"] == registry.AMBER

    _apply_anyway(host_client, stage, chain[:1], 25)
    assert _starts(chain[0]) == [at(tournament, 9, 25)]


def _an_info_only_event_gives_no_warning(stage, chain):
    tournament = stage.league.tournament
    event = _event(
        tournament,
        kind="lunch",
        name="Lunch",
        starts_at=datetime.time(9, 25),
        ends_at=datetime.time(9, 50),
    )
    event.scheduling = "info"
    event.save()
    assert _event_rows(ripple.preview(stage, versions(chain[:1]), 25)) == []


def _a_team_event_only_warns_for_that_team(stage, chain):
    from core.models import TeamEvent

    tournament = stage.league.tournament
    event = TeamEvent.objects.create(
        tournament=tournament,
        kind="interview",
        name="Interview",
        starts_at=at(tournament, 9, 25),
        ends_at=at(tournament, 9, 50),
    )
    event.teams.set([chain[0].home_team])
    assert len(_event_rows(ripple.preview(stage, versions(chain[:1]), 25))) == 1
    event.teams.set([chain[2].home_team])
    assert _event_rows(ripple.preview(stage, versions(chain[:1]), 25)) == []


def _a_shift_to_under_the_threshold_from_now_is_previewed_and_can_be_applied(
    host_client, host, tournament, stage, monkeypatch
):
    """Short notice is a collision in the preview, so the token accepts it."""
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_threshold_minutes = 30
    template.grid_anchor = datetime.time(9)
    template.save(update_fields=["rest_threshold_minutes", "grid_anchor"])
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    match = scheduled_match(stage, sequence=1, start=at(tournament, 9, 50), field=field)
    monkeypatch.setattr(timezone, "now", lambda: at(tournament, 8, 45))
    host_client.force_login(host)  # the tournament day is past the end of the real login

    result = ripple.preview(stage, versions([match]), -50)

    assert not result.errors
    assert registry.SHORT_NOTICE in [c.kind for c in result.collisions]
    assert [match.pk, registry.SHORT_NOTICE] in ripple.load_token(result.token)["accepted"]
    _apply_anyway(host_client, stage, [match], -50)
    assert _starts(match) == [at(tournament, 9)]


# --- a played match can be shifted, with the red confirmation -----------------------------------


def _play(match):
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=1, away_goals=0, home_points=3, away_points=0
        )


def _applying_a_shift_of_a_played_match_needs_the_red_button(host_client, stage, chain):
    _play(chain[1])
    # A shift never moves a played match by itself.
    assert chain[1] not in ripple.preview(stage, versions(chain[:1]), 25).pullable
    _play(chain[2])
    asked = _shift(host_client, stage, chain[2:], 25)
    assert asked.status_code == 409 and asked.json()["strong"]
    (line,) = asked.json()["warnings"]
    assert "This match has already been played. Its result stays" in line

    weak = {**_confirmed(asked), "strong": False}
    assert _shift(host_client, stage, chain[2:], 25, confirm=weak).status_code == 409
    assert _starts(chain[2]) == [at(stage.league.tournament, 9, 50)]

    done = _shift(host_client, stage, chain[2:], 25, confirm=_confirmed(asked))
    assert done.status_code == 200, done.content
    assert _starts(chain[2]) == [at(stage.league.tournament, 10, 15)]
    chain[2].refresh_from_db()
    assert chain[2].status == Match.Status.COMPLETED


def crowd(tournament, stage, chain):
    """chain[0] shifted to 09:25 meets chain[1] on its table, ``clash`` (same team) on another
    table and ``refd`` (same referee) on a third."""
    other, third = (
        open_field(tournament, start=datetime.time(9), end=datetime.time(13)) for _ in range(2)
    )
    clash = scheduled_match(
        stage, sequence=7, start=at(tournament, 9, 25), field=other, home_team=chain[0].home_team
    )
    refd = scheduled_match(stage, sequence=8, start=at(tournament, 9, 25), field=third)
    referee = eligible_referee(stage.league)
    for match in (chain[0], refd):
        MatchRefereeFactory(match=match, referee=referee)
    return type("Crowd", (), {"clash": clash, "refd": refd})


def _the_calendar_shift_moves_the_chosen_matches_and_leaves_the_rest_flagged(
    host_client, stage, chain, crowd
):
    tournament = stage.league.tournament
    before = _starts(chain[0], chain[1], crowd.clash, crowd.refd)
    selection = [chain[0], crowd.clash]  # "shift clash too"; chain[1] and refd left flagged

    # The preview lists the table, team and referee clashes per match and kind.

    j = _shift(host_client, stage, [chain[0]], 25, preview=True).json()

    rows = {(r["match"], r["kind"]): r for r in j["collisions"]}
    expected = {
        FIELD_OVERLAP: chain[1],
        "team_overlap": crowd.clash,
        "referee_overlap": crowd.refd,
    }
    for kind, other in expected.items():
        row = rows[(chain[0].pk, kind)]
        assert row["other"]["id"] == other.pk and row["pull"]  # "shift it too" is offered
        assert row["code"] == chain[0].code and row["name"] and row["level"] == "red"
    # Shifting one of them too drops its row and only its row: the others stay flagged.
    j = _shift(host_client, stage, [chain[0], crowd.clash], 25, preview=True).json()
    kinds = {r["kind"] for r in j["collisions"] if r["match"] == chain[0].pk}
    assert "team_overlap" not in kinds and {FIELD_OVERLAP, "referee_overlap"} <= kinds
    assert {r["id"] for r in j["matches"]} == {chain[0].pk, crowd.clash.pk}
    assert _starts(chain[0], chain[1], crowd.clash, crowd.refd) == before

    asked = _shift(host_client, stage, selection, 25)

    assert asked.status_code == 409 and asked.json()["needs_confirm"]
    assert _starts(chain[0], chain[1], crowd.clash, crowd.refd) == before  # nothing moved yet
    done = _shift(host_client, stage, selection, 25, confirm=_confirmed(asked))
    assert done.status_code == 200, done.content
    assert _starts(chain[0], crowd.clash, chain[1], crowd.refd) == [
        at(tournament, 9, 25),
        at(tournament, 9, 50),
        before[1],
        before[3],
    ]
    entry = [
        e
        for e in LogEntry.objects.filter(object_pk=str(chain[0].pk))
        if "accepted_problems" in e.changes
    ]
    assert entry  # the flagged clashes are logged on the moved match


def _apply_anyway_applies_the_held_plan_only_while_it_is_under_ten_minutes_old(
    host_client, stage, chain, monkeypatch, age_minutes, applies
):
    from django.core import signing

    tournament = stage.league.tournament
    with monkeypatch.context() as aged:
        aged.setattr(
            signing.TimestampSigner,
            "timestamp",
            lambda self: signing.b62_encode(int(time.time()) - age_minutes * 60),
        )
        asked = _shift(host_client, stage, [chain[0]], 25)

    again = _shift(host_client, stage, [chain[0]], 25, confirm=_confirmed(asked))

    if applies:
        assert again.status_code == 200, again.content
        assert _starts(chain[0]) == [at(tournament, 9, 25)]
        return
    assert again.status_code == 409 and again.json()["needs_confirm"]
    # The note says why it asks again; it is not one of the warnings ("Apply anyway" goes by those).
    assert again.json()["note"] == ripple.EXPIRED_NOTE
    assert ripple.EXPIRED_NOTE not in again.json()["warnings"]
    assert _starts(chain[0]) == [at(tournament, 9)]
    done = _shift(host_client, stage, [chain[0]], 25, confirm=_confirmed(again))
    assert done.status_code == 200, done.content
    assert _starts(chain[0]) == [at(tournament, 9, 25)]


def _a_changed_shift_asks_again_with_the_new_plan(host_client, stage, chain):
    tournament = stage.league.tournament
    asked = _shift(host_client, stage, [chain[0]], 25)

    changed = _shift(host_client, stage, chain, 25, confirm=_confirmed(asked))

    assert changed.status_code == 409 and changed.json()["needs_confirm"]
    assert changed.json()["note"] == ripple.CHANGED_NOTE
    assert ripple.CHANGED_NOTE not in changed.json()["warnings"]
    assert changed.json()["head"].startswith("Move 3 matches")
    assert _starts(*chain) == [at(tournament, 9, 25 * i) for i in range(3)]
    done = _shift(host_client, stage, chain, 25, confirm=_confirmed(changed))
    assert done.status_code == 200, done.content
    step = datetime.timedelta(minutes=25)
    assert _starts(*chain) == [at(tournament, 9) + step * (i + 1) for i in range(3)]


def test_ripple_part_1(stage, host_client, tournament, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 1 of 2.)"""
    run_variants(
        [
            _apply_moves_everything_and_logs_one_entry_per_moved_match,
            _a_team_event_only_warns_for_that_team,
            _a_shift_to_under_the_threshold_from_now_is_previewed_and_can_be_applied,
            _applying_a_shift_of_a_played_match_needs_the_red_button,
            _the_calendar_shift_moves_the_chosen_matches_and_leaves_the_rest_flagged,
        ],
        stage=stage,
        host_client=host_client,
        host=host,
        tournament=tournament,
        monkeypatch=monkeypatch,
        lazy={"crowd": crowd, "chain": make_chain},
    )


@pytest.mark.sweep
def test_ripple_part_2(stage, host_client, tournament, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 2 of 2.)"""
    run_variants(
        [
            _leave_flagged_applies_and_shows_in_the_schedule_scan,
            _an_off_grid_shift_is_previewed_and_confirmed_when_applied,
            _a_ripple_into_lunch_warns_amber_and_confirming_applies_it,
            _an_info_only_event_gives_no_warning,
            (
                _apply_anyway_applies_the_held_plan_only_while_it_is_under_ten_minutes_old,
                {"age_minutes": 11, "applies": False},
            ),
            _a_changed_shift_asks_again_with_the_new_plan,
        ],
        stage=stage,
        host_client=host_client,
        host=host,
        tournament=tournament,
        monkeypatch=monkeypatch,
        lazy={"crowd": crowd, "chain": make_chain},
    )
