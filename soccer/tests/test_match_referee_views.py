import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StaffGrant
from core.tests.factories import UserFactory
from soccer import assignments
from soccer.models import Match, MatchReferee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    return MatchFactory(stage=stage, scheduled_start=start)


@pytest.fixture
def referee(tournament):
    return RefereeFactory(tournament=tournament)


def _url(name, match, **extra):
    kwargs = {"slug": match.stage.league.tournament.slug, "code": match.code, **extra}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def _assign_url(match):
    return _url("match_referee_assign", match)


def _remove_url(match, mr):
    return _url("match_referee_remove", match, mr_pk=mr.pk)


def _assignments(match):
    return list(
        MatchReferee.objects.filter(match=match).order_by("pk").values_list("pk", "referee_id")
    )


def _assigned_referee_client(client, match):
    user = UserFactory()
    MatchRefereeFactory(
        match=match, referee=RefereeFactory(tournament=match.stage.league.tournament, user=user)
    )
    client.force_login(user)
    return client


def test_host_can_assign_and_remove(host_client, match, referee):
    resp = host_client.post(_assign_url(match), {"referee": referee.pk, "role": "main"})
    assert resp.status_code == 302
    mr = MatchReferee.objects.get(match=match, referee=referee)
    assert mr.role == "main"

    assert host_client.post(_remove_url(match, mr)).status_code == 302
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()


@pytest.mark.parametrize("who", ["scorer", "assigned_referee"])
def test_non_host_cannot_assign(client_for, client, match, referee, who):
    caller = client_for("scorer") if who == "scorer" else _assigned_referee_client(client, match)
    before = _assignments(match)
    resp = caller.post(_assign_url(match), {"referee": referee.pk, "role": "main"})
    assert resp.status_code == 403
    assert _assignments(match) == before


def test_scorer_cannot_remove(scorer_client, match, referee):
    mr = assignments.assign_referee(match, referee)
    assert scorer_client.post(_remove_url(match, mr)).status_code == 403
    assert _assignments(match) == [(mr.pk, referee.pk)]


def _make_non_scheduled(match, status):
    updates = {"status": status}
    if status == Match.Status.COMPLETED:
        win = match.stage.league.scoring().points_win
        updates.update(home_goals=1, away_goals=0, home_points=win, away_points=0)
    Match.objects.filter(pk=match.pk).update(**updates)


@pytest.mark.parametrize("status", [Match.Status.COMPLETED, Match.Status.CANCELLED])
@pytest.mark.parametrize("action", ["assign", "remove"])
def test_host_cannot_change_referees_on_non_scheduled_match(
    host_client, match, referee, status, action
):
    mr = assignments.assign_referee(match, referee) if action == "remove" else None
    before = _assignments(match)
    _make_non_scheduled(match, status)
    if action == "assign":
        resp = host_client.post(_assign_url(match), {"referee": referee.pk, "role": "main"})
    else:
        resp = host_client.post(_remove_url(match, mr))
    assert resp.status_code in {302, 403}
    if resp.status_code == 302:
        assert resp.url == _url("match_edit", match)
    assert _assignments(match) == before


def test_assign_unknown_referee_is_rejected(host_client, match):
    resp = host_client.post(_assign_url(match), {"referee": "999999", "role": "main"})
    assert resp.status_code == 302
    assert not MatchReferee.objects.filter(match=match).exists()


def test_remove_other_matchs_assignment_is_noop(host_client, match, referee):
    other_mr = assignments.assign_referee(
        MatchFactory(stage=match.stage, scheduled_start=match.scheduled_start), referee
    )
    assert host_client.post(_remove_url(match, other_mr)).status_code == 302
    assert MatchReferee.objects.filter(pk=other_mr.pk).exists()


def test_match_edit_shows_referee_section_for_host(host_client, match, referee):
    # Assigned via the service so no flash message can supply the markers.
    mr = assignments.assign_referee(match, referee)
    body = host_client.get(_url("match_edit", match)).content.decode()
    assert _assign_url(match) in body
    assert _remove_url(match, mr) in body
    assert "No availability window" in body


def test_referee_section_hidden_from_scorer(scorer_client, match, referee):
    mr = assignments.assign_referee(match, referee)
    resp = scorer_client.get(_url("match_edit", match))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert _assign_url(match) not in body
    assert _remove_url(match, mr) not in body


def test_referee_section_hidden_from_assigned_referee(client, match):
    resp = _assigned_referee_client(client, match).get(_url("match_edit", match))
    assert resp.status_code == 200
    assert "referees/assign/" not in resp.content.decode()


def test_coordinator_without_results_rights_sees_no_result_form(client, tournament, match):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.referee_coordinator")
    client.force_login(user)
    resp = client.get(_url("match_edit", match))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert _assign_url(match) in body
    assert "Save result" not in body
    assert 'class="match-edit-form"' not in body
    assert _url("match_referee_app", match) not in body
    assert client.post(_url("match_edit", match), {}).status_code == 403
