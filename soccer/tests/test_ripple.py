"""#388 B6: ripple preview, "shift these too", "leave flagged", stale versions, audit."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse

from soccer.models import Match
from soccer.schedule import ripple
from soccer.schedule.problems import FIELD_OVERLAP, detect
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _url(stage):
    return reverse(
        "soccer:stage_ripple",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


@pytest.fixture
def chain(tournament, stage):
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


def _select(matches):
    return {m.pk: m.version for m in matches}


def test_a_shift_that_runs_into_the_next_match_lists_the_collision(stage, chain):
    result = ripple.preview(stage, _select(chain[:1]), 25)

    assert [c.kind for c in result.collisions] == [FIELD_OVERLAP]
    assert result.collisions[0].other == chain[1]
    assert result.token and not result.errors


def test_shift_these_too_keeps_adding_until_nothing_new_is_pulled_in(stage, chain):
    selection, result = ripple.expand(stage, _select(chain[:1]), 25)

    assert set(selection) == {m.pk for m in chain}
    assert result.collisions == []


def test_a_shift_with_no_collision_has_none(stage, chain):
    result = ripple.preview(stage, _select(chain), 25)
    assert result.collisions == []


def test_apply_moves_everything_and_logs_one_entry_per_moved_match(host_client, stage, chain):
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


def test_leave_flagged_applies_and_shows_in_the_schedule_scan(host_client, stage, chain):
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


def test_a_collision_that_was_not_previewed_is_still_refused(host_client, stage, chain):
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


def test_a_flagged_match_that_changed_since_the_preview_refuses_the_shift(
    host_client, stage, chain
):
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


def test_a_moved_match_that_changed_since_the_preview_refuses_the_shift(host_client, stage, chain):
    result = ripple.preview(stage, _select(chain), 25)
    with unlogged_writes("test data: a version bump behind the preview's back"):
        Match.objects.filter(pk=chain[0].pk).update(version=chain[0].version + 1)

    host_client.post(_url(stage), {"action": "apply", "token": result.token})

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)


def test_a_forged_token_is_refused(host_client, stage, chain):
    host_client.post(_url(stage), {"action": "apply", "token": "nope"})
    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)


def test_the_preview_page_lists_moves_and_collisions_and_changes_nothing(host_client, stage, chain):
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


def test_an_off_grid_shift_is_previewed_and_confirmed_when_applied(host_client, stage, chain):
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


def test_a_team_that_would_overlap_is_a_collision(tournament, stage, chain):
    # The same team in a second field at the shifted time.
    other = open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    clash = scheduled_match(
        stage, sequence=9, start=at(tournament, 9, 25), field=other, home_team=chain[0].home_team
    )
    result = ripple.preview(stage, _select(chain[:1]), 25)
    assert ("team_overlap", clash) in [(c.kind, c.other) for c in result.collisions]


# --- Q-RIPPLE (a): events in the ripple preview ---------------------------------------------


def _event(tournament, **kwargs):
    from core.tests.factories import make_event_block

    kwargs.setdefault("date", tournament.start_date)
    return make_event_block(tournament=tournament, **kwargs)


def _event_rows(result):
    return [c for c in result.collisions if c.kind == "team_event_overlap"]


def test_a_ripple_into_lunch_warns_amber_and_confirming_applies_it(host_client, stage, chain):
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


def test_an_info_only_event_gives_no_warning(stage, chain):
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


def test_a_team_event_only_warns_for_that_team(stage, chain):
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


def test_a_shift_to_under_the_threshold_from_now_is_previewed_and_can_be_applied(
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


def test_v1_12_leaving_a_problem_flagged_needs_the_confirm_button(host_client, stage, chain):
    result = ripple.preview(stage, _select(chain[:1]), 25)

    host_client.post(_url(stage), {"action": "apply", "token": result.token})

    chain[0].refresh_from_db()
    assert chain[0].scheduled_start == at(stage.league.tournament, 9)  # nothing moved


# --- W-3: a played match can be shifted, with the red confirmation -----------------------------


def _play(match):
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=1, away_goals=0, home_points=3, away_points=0
        )


def test_shifting_a_played_match_previews_the_red_warning(stage, chain):
    _play(chain[2])
    chain[2].refresh_from_db()
    result = ripple.preview(stage, _select(chain[2:]), 25)
    assert not result.errors and result.token
    assert [c.kind for c in result.collisions] == ["played_match"]
    assert result.level == "red"


def test_a_played_match_in_the_way_is_not_pulled_along(stage, chain):
    _play(chain[1])
    result = ripple.preview(stage, _select(chain[:1]), 25)
    assert chain[1] not in result.pullable  # a shift never moves a played match by itself


def test_applying_a_shift_of_a_played_match_needs_the_red_button(host_client, stage, chain):
    _play(chain[2])
    chain[2].refresh_from_db()
    result = ripple.preview(stage, _select(chain[2:]), 25)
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


def test_the_shift_preview_page_names_the_played_match_in_red(host_client, stage, chain):
    _play(chain[2])
    chain[2].refresh_from_db()
    response = host_client.post(
        _url(stage),
        {"matches": [chain[2].pk], f"version_{chain[2].pk}": chain[2].version, "minutes": "25"},
    )
    page = response.content.decode()
    assert "This match has already been played. Its result stays" in page
    assert 'data-confirm-level="red"' in page and "the match was already played" in page
