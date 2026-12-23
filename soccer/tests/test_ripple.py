"""#388 B6: ripple preview, "shift these too", "leave flagged", stale versions, audit."""

import datetime
import time

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages

from soccer.models import Match
from soccer.schedule import ripple
from soccer.schedule.problems import FIELD_OVERLAP, detect
from soccer.tests.calendar_moves_helpers import api, post, run_variants, shift_body
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.ripple_helpers import _select, _url
from soccer.tests.ripple_helpers import chain as chain
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    scheduled_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _a_shift_that_runs_into_the_next_match_lists_the_collision(stage, chain):
    result = ripple.preview(stage, _select(chain[:1]), 25)

    assert [c.kind for c in result.collisions] == [FIELD_OVERLAP]
    assert result.collisions[0].other == chain[1]
    assert result.token and not result.errors


def _shift_these_too_keeps_adding_until_nothing_new_is_pulled_in(stage, chain):
    selection, result = ripple.expand(stage, _select(chain[:1]), 25)

    assert set(selection) == {m.pk for m in chain}
    assert result.collisions == []


def _apply_moves_everything_and_logs_one_entry_per_moved_match(host_client, stage, chain):
    _selection, result = ripple.expand(stage, _select(chain[:1]), 25)

    response = host_client.post(_url(stage), {"action": "apply", "token": result.token})

    assert response.status_code == 302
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
        assert len(entries) >= 1
    assert detect(stage.league.tournament) == []


def _leave_flagged_applies_and_shows_in_the_schedule_scan(host_client, stage, chain):
    result = ripple.preview(stage, _select(chain[:1]), 25)

    host_client.post(
        _url(stage), {"action": "apply", "token": result.token, "confirm_blocked": "1"}
    )

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9, 25)
    kinds = {(p.kind, p.match.pk) for p in detect(stage.league.tournament)}
    assert (FIELD_OVERLAP, chain[0].pk) in kinds or (FIELD_OVERLAP, chain[1].pk) in kinds
    entry = [
        e
        for e in LogEntry.objects.filter(object_pk=str(chain[0].pk))
        if "accepted_problems" in e.changes
    ]
    assert entry


def _a_collision_that_was_not_previewed_is_still_refused(host_client, stage, chain):
    tournament = stage.league.tournament
    result = ripple.preview(stage, _select(chain[:1]), 25)
    # After the preview another match takes one of the team's slots: a new kind of collision.
    other = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    with unlogged_writes("test data: a match moved behind the preview's back"):
        Match.objects.filter(pk=chain[2].pk).update(
            home_team=chain[0].home_team, field=other, scheduled_start=at(tournament, 9, 30)
        )

    host_client.post(_url(stage), {"action": "apply", "token": result.token})

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(tournament, 9)


def _a_flagged_match_that_changed_since_the_preview_refuses_the_shift(host_client, stage, chain):
    result = ripple.preview(stage, _select(chain[:1]), 25)
    with unlogged_writes("test data: a version bump behind the preview's back"):
        Match.objects.filter(pk=chain[1].pk).update(version=chain[1].version + 1)

    response = host_client.post(
        _url(stage),
        {"action": "apply", "token": result.token, "confirm_blocked": "1"},
        follow=True,
    )

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)
    assert "changed" in " ".join(str(m) for m in get_messages(response.wsgi_request))


def _a_moved_match_that_changed_since_the_preview_refuses_the_shift(host_client, stage, chain):
    result = ripple.preview(stage, _select(chain), 25)
    with unlogged_writes("test data: a version bump behind the preview's back"):
        Match.objects.filter(pk=chain[0].pk).update(version=chain[0].version + 1)

    host_client.post(_url(stage), {"action": "apply", "token": result.token})

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)


def _the_preview_page_lists_moves_and_collisions_and_changes_nothing(host_client, stage, chain):
    body = {
        "action": "preview",
        "minutes": "25",
        "matches": [chain[0].pk],
        f"version_{chain[0].pk}": chain[0].version,
    }
    page = host_client.post(_url(stage), body)

    assert page.status_code == 200
    assert b'data-collision="field_overlap"' in page.content
    assert f"Shift {chain[1].code} too".encode() in page.content
    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)

    added = host_client.post(_url(stage), {**body, "action": f"add:{chain[1].pk}"})
    assert added.content.count(b"data-move=") == 2


def _an_off_grid_shift_is_previewed_and_confirmed_when_applied(host_client, stage, chain):
    body = {
        "action": "preview",
        "minutes": "5",
        "matches": [chain[0].pk],
        f"version_{chain[0].pk}": chain[0].version,
    }
    result = ripple.preview(stage, _select(chain[:1]), 5)
    assert result.has_off_grid
    response = host_client.post(_url(stage), body)
    assert response.status_code == 200
    assert b"Unaligned slot" in response.content
    assert b"Confirm with Shift anyway" in response.content
    applied = host_client.post(
        _url(stage), {"action": "apply", "token": result.token, "confirm_blocked": "1"}
    )
    assert applied.status_code == 302
    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9, 5)
    entry = LogEntry.objects.filter(
        object_pk=str(chain[0].pk), action=LogEntry.Action.UPDATE
    ).latest("pk")
    assert "confirmed_off_grid" in entry.changes


def _a_team_that_would_overlap_is_a_collision(tournament, stage, chain):
    # The same team in a second field at the shifted time.
    other = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    clash = scheduled_match(
        stage, sequence=9, start=at(tournament, 9, 25), field=other, home_team=chain[0].home_team
    )
    result = ripple.preview(stage, _select(chain[:1]), 25)
    assert ("team_overlap", clash) in [(c.kind, c.other) for c in result.collisions]


# --- Q-RIPPLE (a): events in the ripple preview ---------------------------------------------


def _chain(tournament, stage):
    """Three back-to-back matches on one field, 09:00, 09:25, 09:50 (no rest rule)."""
    slot_25(tournament)
    template = tournament.schedule_template
    template.grid_anchor = datetime.time(9)
    template.rest_threshold_minutes = 0
    template.save(update_fields=["grid_anchor", "rest_threshold_minutes"])
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    return [
        scheduled_match(stage, sequence=i + 1, start=at(tournament, 9, 25 * i), field=field)
        for i in range(3)
    ]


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
    result = ripple.preview(stage, _select(chain[2:]), 0)  # nothing moves: no overlap with 09:50
    assert _event_rows(result) == []
    result = ripple.preview(stage, _select(chain[:1]), 25)
    rows = _event_rows(result)
    assert [r.message.startswith("this overlaps a calendar item: Lunch") for r in rows] == [
        True
    ] and rows[0].warning

    page = host_client.post(
        _url(stage),
        {
            "action": "preview",
            "minutes": 25,
            "matches": [chain[0].pk],
            f"version_{chain[0].pk}": chain[0].version,
        },
    )
    html = page.content.decode()
    assert (
        'data-severity="warning"' in html
        and "this overlaps a calendar item: Lunch" in html
        and "Shift anyway" in html
    )

    host_client.post(
        _url(stage), {"action": "apply", "token": result.token, "confirm_blocked": "1"}
    )
    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(tournament, 9, 25)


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
    assert _event_rows(ripple.preview(stage, _select(chain[:1]), 25)) == []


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
    assert len(_event_rows(ripple.preview(stage, _select(chain[:1]), 25))) == 1
    event.teams.set([chain[2].home_team])
    assert _event_rows(ripple.preview(stage, _select(chain[:1]), 25)) == []


def _a_shift_to_under_the_threshold_from_now_is_previewed_and_can_be_applied(
    host_client, tournament, stage, monkeypatch
):
    """V1-1: short notice is a collision in the preview, so the token accepts it."""
    from django.utils import timezone

    from soccer.schedule import warnings as registry

    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_threshold_minutes = 30
    template.grid_anchor = datetime.time(9)
    template.save(update_fields=["rest_threshold_minutes", "grid_anchor"])
    field = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    match = scheduled_match(stage, sequence=1, start=at(tournament, 9, 50), field=field)
    from soccer.schedule import changes as schedule_changes

    monkeypatch.setattr(
        schedule_changes,
        "timezone",
        type(
            "Clock",
            (),
            {
                "now": staticmethod(lambda: at(tournament, 8, 45)),
                "is_naive": staticmethod(timezone.is_naive),
            },
        ),
    )

    result = ripple.preview(stage, _select([match]), -50)

    assert not result.errors
    assert registry.SHORT_NOTICE in [c.kind for c in result.collisions]
    assert [match.pk, registry.SHORT_NOTICE] in ripple.load_token(result.token)["accepted"]
    response = host_client.post(
        _url(stage), {"action": "apply", "token": result.token, "confirm_blocked": "1"}
    )
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def _v1_12_leaving_a_problem_flagged_needs_the_confirm_button(host_client, stage, chain):
    result = ripple.preview(stage, _select(chain[:1]), 25)

    host_client.post(_url(stage), {"action": "apply", "token": result.token})

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)  # nothing moved
    # A forged token moves nothing either.
    host_client.post(_url(stage), {"action": "apply", "token": "nope"})
    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)


# --- W-3: a played match can be shifted, with the red confirmation -----------------------------


def _play(match):
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=1, away_goals=0, home_points=3, away_points=0
        )


def _a_played_match_in_the_way_is_not_pulled_along(stage, chain):
    _play(chain[1])
    result = ripple.preview(stage, _select(chain[:1]), 25)
    assert chain[1] not in result.pullable  # a shift never moves a played match by itself


def _applying_a_shift_of_a_played_match_needs_the_red_button(host_client, stage, chain):
    _play(chain[2])
    chain[2].refresh_from_db()
    result = ripple.preview(stage, _select(chain[2:]), 25)
    assert not result.errors and result.token
    assert [c.kind for c in result.collisions] == ["played_match"]
    assert result.level == "red"
    page = host_client.post(
        _url(stage),
        {"matches": [chain[2].pk], f"version_{chain[2].pk}": chain[2].version, "minutes": "25"},
    ).content.decode()
    assert "This match has already been played. Its result stays" in page
    assert 'data-confirm-level="red"' in page and "the match was already played" in page
    for extra in ({}, {"confirm_blocked": "1"}):
        response = host_client.post(
            _url(stage), {"action": "apply", "token": result.token, **extra}
        )
        assert response.status_code == 302
        errors = [str(m) for m in get_messages(response.wsgi_request)]
        assert errors and "already been played" in errors[0]
        chain[2].refresh_from_db()
        assert chain[2].scheduled_start == at(stage.league.tournament, 9, 50)
    host_client.post(_url(stage), {"action": "apply", "token": result.token, "confirm_red": "1"})
    chain[2].refresh_from_db()
    assert chain[2].scheduled_start == at(stage.league.tournament, 10, 15)
    assert chain[2].status == Match.Status.COMPLETED


# --- SSC-071: the ripple on the Calendar's shift ------------------------------------------------


def _shift(client, stage, matches, minutes, **extra):
    url = api("calendar_shift", stage.league.tournament)
    return post(client, url, shift_body(None, matches, minutes, **extra))


def _confirmed(asked):
    j = asked.json()
    return {"shift": True, "strong": j["strong"], "published": True, "token": j["token"]}


def _starts(*matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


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


def _the_calendar_preview_lists_table_team_and_referee_clashes_per_match_and_kind(
    host_client, stage, chain, crowd
):
    before = _starts(chain[0], chain[1], crowd.clash, crowd.refd)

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


def _the_calendar_shift_moves_the_chosen_matches_and_leaves_the_rest_flagged(
    host_client, stage, chain, crowd
):
    tournament = stage.league.tournament
    before = _starts(chain[0], chain[1], crowd.clash, crowd.refd)
    selection = [chain[0], crowd.clash]  # "shift clash too"; chain[1] and refd left flagged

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


def test_ripple(stage, host_client, tournament, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _a_shift_that_runs_into_the_next_match_lists_the_collision,
            _shift_these_too_keeps_adding_until_nothing_new_is_pulled_in,
            _apply_moves_everything_and_logs_one_entry_per_moved_match,
            _leave_flagged_applies_and_shows_in_the_schedule_scan,
            _a_collision_that_was_not_previewed_is_still_refused,
            _a_flagged_match_that_changed_since_the_preview_refuses_the_shift,
            _a_moved_match_that_changed_since_the_preview_refuses_the_shift,
            _the_preview_page_lists_moves_and_collisions_and_changes_nothing,
            _an_off_grid_shift_is_previewed_and_confirmed_when_applied,
            _a_team_that_would_overlap_is_a_collision,
            _a_ripple_into_lunch_warns_amber_and_confirming_applies_it,
            _an_info_only_event_gives_no_warning,
            _a_team_event_only_warns_for_that_team,
            _a_shift_to_under_the_threshold_from_now_is_previewed_and_can_be_applied,
            _v1_12_leaving_a_problem_flagged_needs_the_confirm_button,
            _a_played_match_in_the_way_is_not_pulled_along,
            _applying_a_shift_of_a_played_match_needs_the_red_button,
            _the_calendar_preview_lists_table_team_and_referee_clashes_per_match_and_kind,
            _the_calendar_shift_moves_the_chosen_matches_and_leaves_the_rest_flagged,
            (
                _apply_anyway_applies_the_held_plan_only_while_it_is_under_ten_minutes_old,
                {"age_minutes": 9, "applies": True},
            ),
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
        lazy={"crowd": crowd, "chain": _chain},
    )
