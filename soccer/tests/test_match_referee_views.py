import datetime

import pytest
from django.utils import timezone

from soccer.models import Match, MatchReferee, SoccerStageConfig
from soccer.referees import assignments
from soccer.tests.audit_helpers import log_entries
from soccer.tests.factories import (
    MatchFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from tests.audit_guard import unlogged_writes
from tests.facets import scenario
from tests.helpers import change, make_caller, pick_rows, signed_in, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    return MatchFactory(stage=stage, scheduled_start=start)


@pytest.fixture
def referee(tournament):
    return RefereeFactory(tournament=tournament)


def _assign_url(match):
    return url("soccer:match_referee_assign", match)


def _remove_url(match, mr):
    return url("soccer:match_referee_remove", match, mr_pk=mr.pk)


def _assignments(match):
    return list(
        MatchReferee.objects.filter(match=match).order_by("pk").values_list("pk", "referee_id")
    )


def facet_host_can_assign_and_remove(host_client, match, referee):
    resp = host_client.post(_assign_url(match), {"referee": referee.pk, "role": "main"})
    assert resp.status_code == 302
    mr = MatchReferee.objects.get(match=match, referee=referee)
    assert mr.role == "main"

    assert host_client.post(_remove_url(match, mr)).status_code == 302
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()


def facet_an_unassigned_referee_cannot_remove(client_for, match, referee):
    mr = assignments.assign_referee(match, referee)
    assert client_for("referee").post(_remove_url(match, mr)).status_code == 403
    assert _assignments(match) == [(mr.pk, referee.pk)]


def _make_non_scheduled(match, status):
    updates = {"status": status}
    if status == Match.Status.COMPLETED:
        win = match.stage.league.scoring().points_win
        updates.update(home_goals=1, away_goals=0, home_points=win, away_points=0)
    with unlogged_writes("test data: a match that is no longer scheduled"):
        Match.objects.filter(pk=match.pk).update(**updates)


@pytest.mark.parametrize("action", ["assign", "remove"])
def facet_host_cannot_change_referees_on_a_cancelled_match_and_is_told_why(
    host_client, match, referee, action
):
    mr = assignments.assign_referee(match, referee) if action == "remove" else None
    before = _assignments(match)
    _make_non_scheduled(match, Match.Status.CANCELLED)
    if action == "assign":
        resp = host_client.post(_assign_url(match), {"referee": referee.pk, "role": "main"})
    else:
        resp = host_client.post(_remove_url(match, mr))
    assert resp.status_code == 302 and resp.url == url("soccer:match_edit", match)
    assert _assignments(match) == before
    page = host_client.get(resp.url).content.decode()
    assert "scheduled or played" in page and "cancelled" in page  # never a silent no-op


@pytest.mark.parametrize("action", ["assign", "remove"])
def facet_referees_on_a_played_match_change_only_with_the_red_confirmation(
    host_client, match, referee, action
):
    """W-3: never blocked. The played match shows the red step; its result stays."""
    mr = assignments.assign_referee(match, referee) if action == "remove" else None
    before = _assignments(match)
    _make_non_scheduled(match, Match.Status.COMPLETED)
    match.refresh_from_db()
    assert match.is_assignable  # who officiated is part of the record (W-26)
    score = (match.home_goals, match.away_goals, match.status)
    post = {"referee": referee.pk, "role": "main"} if action == "assign" else {}
    address = _assign_url(match) if action == "assign" else _remove_url(match, mr)

    resp = host_client.post(address, post)
    assert resp.status_code == 200
    page = resp.content.decode()
    assert (
        "This match has already been played. Its result stays; only the schedule record changes."
        in page
    )
    assert 'name="confirm_red"' in page and "played_match" in page
    assert _assignments(match) == before  # nothing written by the question

    # An amber confirmation never covers it.
    amber = host_client.post(
        address, {**post, "confirm_blocked": "1", "confirm_kinds": "played_match"}
    )
    assert amber.status_code == 200 and _assignments(match) == before

    done = host_client.post(address, {**post, "confirm_red": "1", "confirm_kinds": "played_match"})
    assert done.status_code == 302 and done.url == url("soccer:match_edit", match)
    if action == "assign":
        assert MatchReferee.objects.filter(match=match, referee=referee).exists()
    else:
        assert not MatchReferee.objects.filter(pk=mr.pk).exists()
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals, match.status) == score  # the result stays


def facet_played_match_page_shows_the_referee_section_with_the_red_note(host_client, match):
    _make_non_scheduled(match, Match.Status.COMPLETED)
    page = host_client.get(url("soccer:match_edit", match)).content.decode()
    assert "data-played-note" in page and 'id="assign-referee"' in page


def facet_played_match_with_a_conflicted_referee_asks_red_then_the_conflict(
    host_client, match, referee
):
    RefereeTeamConflictFactory(referee=referee, team=match.home_team)
    _make_non_scheduled(match, Match.Status.COMPLETED)
    post = {
        "referee": referee.pk,
        "role": "main",
        "confirm_red": "1",
        "confirm_kinds": "played_match",
    }
    resp = host_client.post(_assign_url(match), post)
    assert resp.status_code == 200 and "confirm_conflict" in resp.content.decode()
    assert 'name="confirm_red"' in resp.content.decode()  # carried to the next step
    resp = host_client.post(_assign_url(match), {**post, "confirm_conflict": "on"})
    assert resp.status_code == 302
    assert MatchReferee.objects.filter(match=match, referee=referee).exists()


def facet_assign_unknown_referee_is_rejected(host_client, match):
    resp = host_client.post(_assign_url(match), {"referee": "999999", "role": "main"})
    assert resp.status_code == 302
    assert not MatchReferee.objects.filter(match=match).exists()


def facet_remove_other_matchs_assignment_is_noop(host_client, match, referee):
    other_mr = assignments.assign_referee(
        MatchFactory(stage=match.stage, scheduled_start=match.scheduled_start), referee
    )
    assert host_client.post(_remove_url(match, other_mr)).status_code == 302
    assert MatchReferee.objects.filter(pk=other_mr.pk).exists()


@pytest.mark.parametrize("who", ["host", "soccer.committee"])
@pytest.mark.parametrize("validation", ["form", "model"])
def facet_invalid_result_preserves_referee_section(client_for, match, referee, who, validation):
    mr = assignments.assign_referee(match, referee, MatchReferee.Role.ASSISTANT)
    match.refresh_from_db()  # an assignment bumps the match version
    available = RefereeFactory(tournament=referee.tournament)
    page = client_for(who).get(url("soccer:match_edit", match)).content.decode()
    assert _assign_url(match) in page and _remove_url(match, mr) in page
    data = {
        "version": match.version,
        "status": Match.Status.COMPLETED,
        "home_goals": "",
        "away_goals": "3",
    }
    if validation == "model":
        change(match.stage, stage_type="single_elim")
        data["home_goals"] = "3"

    response = client_for(who).post(url("soccer:match_edit", match), data)

    assert response.status_code == 400
    body = response.content.decode()
    error = "Required for this status." if validation == "form" else "winner"
    assert error in body
    assert "No referees assigned yet." not in body
    assert _assign_url(match) in body and _remove_url(match, mr) in body
    assert "No availability window" in body
    assert f'type="radio" name="referee" value="{available.pk}"' in body and str(available) in body
    for value, label in MatchReferee.Role.choices:
        assert (value, label) in [(v, lb) for v, lb, _c in pick_rows(body, "role")]
    section = response.context["referee_section"]
    assert [item["mr"] for item in section["assignees"]] == [mr]
    assert section["referee_options"] == [(available.pk, str(available))]
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert match.version == data["version"]
    assert _assignments(match) == [(mr.pk, referee.pk)]


@pytest.mark.parametrize("method", ["get", "post"])
def facet_referee_section_hidden_from_assigned_referee(client, match, method):
    signed_in(make_caller("assigned_referee", match.stage.league.tournament, match=match), client)
    resp = getattr(client, method)(
        url("soccer:match_edit", match),
        {"version": match.version, "status": Match.Status.COMPLETED},
    )
    assert resp.status_code == (200 if method == "get" else 400)
    assert "referee_section" not in resp.context
    assert "referees/assign/" not in resp.content.decode()


def facet_picker_names_a_conflict_without_the_reason(host_client, match, referee):
    RefereeTeamConflictFactory(referee=referee, team=match.home_team, reason="Private reason")
    body = host_client.get(url("soccer:match_edit", match)).content.decode()
    why = f"conflict of interest with the home team ({match.home_team.name})"
    assert "data-picklist" in body and f'type="radio" name="referee" value="{referee.pk}"' in body
    assert "<select" not in body
    assert f"{referee} — {why}" in body
    assert f"{referee}: {why}. Assigning them asks you to confirm." in body
    assert "Private reason" not in body


def facet_assigning_a_conflicted_referee_asks_to_confirm_first(host_client, match, referee):
    RefereeTeamConflictFactory(referee=referee, team=match.away_team, reason="Private reason")
    response = host_client.post(_assign_url(match), {"referee": referee.pk, "role": "assistant"})
    assert response.status_code == 200
    body = response.content.decode()
    assert f"has a conflict of interest with the away team ({match.away_team.name})" in body
    assert 'name="confirm_conflict"' in body
    assert '<input type="hidden" name="role" value="assistant">' in body
    assert "Private reason" not in body
    assert _assignments(match) == []

    # Submitting the confirm step without the tick asks again.
    response = host_client.post(
        _assign_url(match), {"referee": referee.pk, "role": "assistant", "confirm_step": "1"}
    )
    assert response.status_code == 200
    assert b"Tick the box to confirm" in response.content
    assert _assignments(match) == []


@pytest.mark.parametrize("role", ["host", "soccer.committee"])
def facet_a_referee_manager_confirms_a_conflicted_assignment(client_for, match, referee, role):
    RefereeTeamConflictFactory(referee=referee, team=match.away_team)
    response = client_for(role).post(
        _assign_url(match),
        {"referee": referee.pk, "role": "main", "confirm_step": "1", "confirm_conflict": "on"},
    )
    assert response.status_code == 302
    [mr] = MatchReferee.objects.filter(match=match)
    assert (mr.referee, mr.role) == (referee, "main")
    entry = log_entries(mr).get()
    assert entry.additional_data["event"] == assignments.CONFLICT_OVERRIDE_EVENT
    messages = [str(m) for m in response.wsgi_request._messages]
    assert any("Conflict of interest with the away team" in m for m in messages)


def facet_unassigned_referee_cannot_confirm_a_conflicted_assignment(client_for, match, referee):
    RefereeTeamConflictFactory(referee=referee, team=match.away_team)
    response = client_for("referee").post(
        _assign_url(match), {"referee": referee.pk, "role": "main", "confirm_conflict": "on"}
    )
    assert response.status_code == 403
    assert _assignments(match) == []


def facet_match_page_flags_a_match_that_needs_a_referee(host_client, match, referee):
    body = host_client.get(url("soccer:match_edit", match)).content.decode()
    assert "Needs a referee." in body
    assert "0 of 1 assigned." in body

    assignments.assign_referee(match, referee)
    body = host_client.get(url("soccer:match_edit", match)).content.decode()
    assert "Needs a referee." not in body


def facet_the_stages_own_referee_count_decides_whether_a_match_needs_one(
    host_client, match, referee
):
    """A stage's referees per match (#376) overrides the tournament's for the flag too."""
    config, _ = SoccerStageConfig.objects.update_or_create(
        stage=match.stage, defaults={"rr_legs": 1, "referees_per_match": 0}
    )
    assert (
        "Needs a referee." not in host_client.get(url("soccer:match_edit", match)).content.decode()
    )

    change(config, referees_per_match=2)
    assignments.assign_referee(match, referee)
    body = host_client.get(url("soccer:match_edit", match)).content.decode()
    assert "Needs a referee." in body
    assert "1 of 2 assigned." in body


test_scenarios = scenario("match")
