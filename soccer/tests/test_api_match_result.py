import datetime as dt
import logging
import threading

import pytest
from auditlog.models import LogEntry
from django.db import connection, transaction
from django.db.models import F
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from prometheus_client import REGISTRY

from core.models import League, Tournament
from core.tests.factories import TeamFactory, UserFactory
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.api import reconcile
from soccer.api import views as api_views
from soccer.api.views import MatchResultAPIView, _legacy_request_hash, _request_hash
from soccer.models import Match, MatchCapabilityToken, ResultSubmission
from soccer.tests.factories import MatchFactory, ModuleFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.views import match_edit
from tests.audit_guard import unlogged_writes
from tests.helpers import entry_markers

pytestmark = pytest.mark.django_db

OLD_MAC, OTHER_MAC, NEW_MAC = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EF:01"


@pytest.fixture
def match():
    return MatchFactory()


@pytest.fixture
def minted(match):
    return mint_scorer_token(match)


@pytest.fixture
def token(minted):
    return minted[0]


@pytest.fixture
def scorer(minted):
    return minted[2]


@pytest.fixture
def submit(client, match, minted):
    """POST a 2:1 result under key ``k1`` at the match's in-memory version; kwargs override."""

    def send(**fields):
        body = {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            **fields,
        }
        return client.post(
            reverse("soccer_api:match_result"),
            data=body,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {minted[1]}",
        )

    return send


def _complete(match, reporter, **fields):
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=reporter,
            **fields,
        )


def _store(token, request_hash, body=None, key="k1"):
    return ResultSubmission.objects.create(
        token=token,
        idempotency_key=key,
        request_hash=request_hash,
        response_status=200,
        response_body=body or {"ok": True},
    )


def _modules_report(mac=NEW_MAC):
    return {"home": [{"robot": 1, "mac": mac, "connected": True}], "away": []}


# -- validation ------------------------------------------------------------------


def test_invalid_body_is_422_and_leaves_match_untouched(submit, match):
    cases = [
        ({"idempotency_key": None}, "idempotency_key"),
        ({"idempotency_key": "   "}, "idempotency_key"),
        ({"home_goals": -1}, "home_goals"),
        ({"away_goals": True}, "away_goals"),
        ({"version": "1.0"}, "version"),
        *(({"comment": bad}, "comment") for bad in (False, 0, [], {}, "a\x00b")),
        *(({"comment_teams": bad}, "comment_teams") for bad in (1, "1", [True], ["1"], {})),
        *(
            ({field: bad}, field)
            for field in ("home_confirmed", "away_confirmed")
            for bad in (0, 1, "true", "false", [], {})
        ),
    ]
    for fields, error_key in cases:
        resp = submit(**fields)
        assert resp.status_code == 422, fields
        body = resp.json()
        assert (body["ok"], body["reason"]) == (False, "invalid"), fields
        assert error_key in body["errors"], fields
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED, fields


def test_non_object_json_body_is_422(client, minted):
    resp = client.post(
        reverse("soccer_api:match_result"),
        data="[1, 2]",
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {minted[1]}",
    )
    assert resp.status_code == 422
    assert resp.json()["errors"] == {"__all__": ["malformed body"]}


# -- happy path and replays --------------------------------------------------------


def test_comment_marks_only_the_matchs_teams(submit, match):
    other = TeamFactory(league=match.stage.league)
    resp = submit(comment="Loose bumper", comment_teams=[match.away_team_id, other.pk])
    assert resp.status_code == 200
    match.refresh_from_db()
    assert (match.comment_about_home, match.comment_about_away) == (False, True)


def test_happy_path_completes_consumes_and_audits(submit, match, token, scorer):
    resp = submit()
    assert resp.status_code == 200
    match.refresh_from_db()
    assert resp.json() == {
        "ok": True,
        "code": match.code,
        "home_goals": 2,
        "away_goals": 1,
        "home_points": match.home_points,
        "away_points": match.away_points,
        "home_confirmed": False,
        "away_confirmed": False,
        "version": match.version,
        "propagation_failed": False,
        "warnings": [],
    }
    assert match.status == Match.Status.COMPLETED
    assert match.reported_by_id == scorer.pk
    assert (match.home_confirmed, match.away_confirmed) == (False, False)
    assert match.device_submitted_at is None  # no device time sent, none stored
    token.refresh_from_db()
    assert token.consumed_at is not None
    entry = LogEntry.objects.get_for_object(match).latest("id")
    _assert_from_the_referee_app(entry, token, match, scorer)
    assert entry.additional_data["event"] == "result_entered"


def _assert_from_the_referee_app(entry, token, match, scorer):
    """The marker, actor and address every write of a submission carries."""
    assert entry.actor_id == scorer.pk
    assert entry.remote_addr == "127.0.0.1"
    markers = entry_markers(entry)
    markers.pop("event", None)  # a named event (#399) depends on the write, not the link
    assert markers.pop("context") == "gameplay"  # the app runs during a game
    assert markers == {
        "via_token": {"id": token.pk, "match": match.code},
        "tournament_id": match.stage.league.tournament_id,
    }
    assert entry.additional_data["source"] == "referee_app"


def test_propagated_placeholder_is_audited_as_coming_from_the_referee_app(
    submit, match, token, scorer
):
    dependent = MatchFactory(
        stage=match.stage,
        home_team=None,
        home_placeholder=f"Winner of {match.code}",
    )
    assert submit().status_code == 200
    dependent.refresh_from_db()
    assert dependent.home_team_id == match.home_team_id
    entry = LogEntry.objects.get_for_object(dependent).latest("id")
    assert "home_team" in entry.changes_dict
    # The marker names the submitted match, not the dependent one.
    _assert_from_the_referee_app(entry, token, match, scorer)


@pytest.mark.parametrize("home, away", [(True, True), (True, False)])
def test_confirmations_are_stored_echoed_and_audited(submit, match, home, away):
    resp = submit(home_confirmed=home, away_confirmed=away)
    assert resp.status_code == 200
    assert (resp.json()["home_confirmed"], resp.json()["away_confirmed"]) == (home, away)
    match.refresh_from_db()
    assert (match.home_confirmed, match.away_confirmed) == (home, away)
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("id")
    assert entry.changes_dict["home_confirmed"] == ["False", "True"]


@pytest.mark.parametrize("extra", [{}, {"home_confirmed": True}])
def test_same_key_replay_returns_the_stored_response(submit, token, extra):
    first = submit(**extra)
    second = submit(**extra)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert ResultSubmission.objects.filter(token=token).count() == 1


@pytest.mark.parametrize(
    "first, second",
    [
        ({}, {"home_goals": 5, "away_goals": 5}),
        (
            {"home_confirmed": True, "away_confirmed": True},
            {"home_confirmed": True, "away_confirmed": False},
        ),
        ({"actual_modules": _modules_report(OLD_MAC)}, {"actual_modules": _modules_report()}),
        ({"comment": "Loose bumper"}, {"comment": "Loose bumper", "comment_teams": [1]}),
    ],
)
def test_same_key_different_payload_is_409_reuse(submit, first, second):
    assert submit(**first).status_code == 200
    resp = submit(**second)
    assert resp.status_code == 409
    assert resp.json() == {"ok": False, "reason": "idempotency_key_reused"}


@pytest.mark.parametrize(
    "stored_hash, extra, replayed",
    [
        (_legacy_request_hash(2, 1, ""), {}, True),
        (_legacy_request_hash(2, 1, ""), {"home_confirmed": True}, False),
        (_request_hash(2, 1, "", False, False), {"actual_modules": _modules_report()}, True),
        (_request_hash(2, 1, "", False, False), {"comment_teams": []}, True),
        (_request_hash(2, 1, "", False, False), {"comment_teams": [1]}, False),
        (_legacy_request_hash(2, 1, ""), {"comment_teams": [1]}, False),
    ],
)
def test_historical_hash_shapes(submit, token, stored_hash, extra, replayed):
    stored = _store(token, stored_hash, {"ok": True, "stored": True})
    resp = submit(**extra)
    if replayed:
        assert resp.status_code == 200
        assert resp.json() == stored.response_body
    else:
        assert resp.status_code == 409
        assert resp.json()["reason"] == "idempotency_key_reused"
    assert ResultSubmission.objects.filter(token=token).count() == 1


# -- single use ------------------------------------------------------------------


@pytest.mark.parametrize("reopen", [False, True])
def test_new_key_on_a_consumed_token_is_409_consumed(submit, match, token, reopen):
    assert submit().status_code == 200
    if reopen:
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.SCHEDULED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
            version=F("version") + 1,
        )
    match.refresh_from_db()
    resp = submit(home_goals=5, away_goals=0, idempotency_key="k2")
    assert resp.status_code == 409
    assert resp.json()["reason"] == "consumed"
    assert resp.json()["current"]["status"] == match.status
    match.refresh_from_db()
    assert match.home_goals == (None if reopen else 2)
    assert ResultSubmission.objects.filter(token=token).count() == 1


def test_record_consumes_once_and_replays_under_the_lock(token):
    view = MatchResultAPIView()
    request_hash = _request_hash(2, 1, "")

    first, replayed = view._record(token, "k1", request_hash, 200, {"n": 1})
    assert not replayed and first.idempotency_key == "k1"
    replay, replayed = view._record(token, "k1", request_hash, 200, {"n": 2})
    assert replayed and replay == first
    assert (replay.response_status, replay.response_body) == (200, {"n": 1})
    assert view._record(token, "k2", request_hash, 200, {"n": 3}) is None
    assert ResultSubmission.objects.filter(token=token).count() == 1


# -- archived tournament -----------------------------------------------------------


def _archive(match):
    tournament = match.stage.league.tournament
    tournament.is_archived = True
    tournament.save()


def test_archived_tournament_refuses_new_results(submit, match, token):
    _archive(match)
    resp = submit()
    assert resp.status_code == 423
    assert resp.json() == {"ok": False, "reason": "archived"}
    match.refresh_from_db()
    token.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.SCHEDULED, None)
    assert token.consumed_at is None
    assert not ResultSubmission.objects.filter(token=token).exists()


def test_archived_tournament_still_replays_an_accepted_result(submit, match):
    # The write landed before the archive; a retry that lost its reply must still hear 200.
    first = submit()
    _archive(match)
    replay = submit()
    assert replay.status_code == 200
    assert replay.json() == first.json()


def test_archive_landing_after_auth_writes_nothing(submit, match, token, monkeypatch):
    # The archive commits after auth loaded the tournament: the commit must re-read it.
    real_validate = api_views.shadow_validate_match_payload

    def archive_then_validate(m, payload):
        # Another request archiving the tournament mid-submit.
        with unlogged_writes("test data: a concurrent archive"):
            Tournament.objects.filter(pk=m.stage.league.tournament_id).update(
                is_archived=True, archived_at=timezone.now()
            )
        return real_validate(m, payload)

    monkeypatch.setattr(api_views, "shadow_validate_match_payload", archive_then_validate)
    resp = submit()
    assert resp.status_code == 423
    assert resp.json() == {"ok": False, "reason": "archived"}
    match.refresh_from_db()
    token.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert token.consumed_at is None
    assert not ResultSubmission.objects.filter(token=token).exists()


# -- CAS misses and recovery -------------------------------------------------------


def test_stale_version_on_scheduled_row_is_409_conflict(submit, match, token):
    """Result CAS is strict: no stale-version tolerance for a still-scheduled row (#148)."""
    stale_version = match.version
    Match.objects.filter(pk=match.pk).update(version=stale_version + 1)
    resp = submit(version=stale_version)
    assert resp.status_code == 409
    assert resp.json()["reason"] == "conflict"
    match.refresh_from_db()
    assert (match.status, match.version) == (Match.Status.SCHEDULED, stale_version + 1)
    token.refresh_from_db()
    assert token.consumed_at is None


def test_stale_version_after_team_reassignment_is_409_conflict(submit, match):
    stale_version = match.version
    replacement = TeamFactory(league=match.stage.league)
    match.home_team = replacement
    match.save(update_fields=["home_team"])
    resp = submit(version=stale_version)
    assert resp.status_code == 409
    match.refresh_from_db()
    assert resp.json() == {
        "ok": False,
        "reason": "conflict",
        "current": {
            "status": "scheduled",
            "home_goals": None,
            "away_goals": None,
            "version": match.version,
        },
    }
    assert match.home_team_id == replacement.pk


@pytest.mark.parametrize(
    "goals, own_write, stored_confirmed, request_confirmed",
    [
        ((3, 3), False, False, False),
        ((2, 1), False, False, False),
        ((2, 1), True, False, True),
    ],
    ids=["other-result", "other-reporter", "confirmation-mismatch"],
)
def test_completed_elsewhere_is_409_terminal(
    submit, match, token, scorer, goals, own_write, stored_confirmed, request_confirmed
):
    reporter = scorer if own_write else UserFactory()
    with unlogged_writes("stands in for a concurrent writer"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=goals[0],
            away_goals=goals[1],
            reported_by=reporter,
            home_confirmed=stored_confirmed,
        )
    resp = submit(home_confirmed=request_confirmed)
    assert resp.status_code == 409
    assert resp.json() == {
        "ok": False,
        "reason": "terminal",
        "current": {
            "status": "completed",
            "home_goals": goals[0],
            "away_goals": goals[1],
            "version": match.version,
            "reported_by": reporter.pk,
        },
    }
    assert not ResultSubmission.objects.filter(token=token).exists()
    token.refresh_from_db()
    assert token.consumed_at is None


def test_own_committed_but_unrecorded_write_is_recovered(submit, match, token, scorer, monkeypatch):
    _complete(match, scorer, home_confirmed=True)
    monkeypatch.setattr(
        api_views, "resolve_downstream_placeholders_best_effort", lambda *a, **k: False
    )
    resp = submit(home_confirmed=True, away_confirmed=False)
    assert resp.status_code == 200
    body = resp.json()
    assert (body["home_confirmed"], body["away_confirmed"]) == (True, False)
    assert body["propagation_failed"] is True
    token.refresh_from_db()
    assert token.consumed_at is not None


@pytest.mark.parametrize("marked, recovered", [("away", True), ("home", False)])
def test_recovery_needs_the_saved_comment_marks(submit, match, token, scorer, marked, recovered):
    _complete(match, scorer, comment="Loose bumper", comment_about_away=True)
    team = match.away_team_id if marked == "away" else match.home_team_id
    resp = submit(comment="Loose bumper", comment_teams=[team])
    assert (resp.status_code == 200) is recovered
    token.refresh_from_db()
    assert (token.consumed_at is not None) is recovered


def test_recovery_still_records_a_committed_result_after_archive(
    submit, match, token, scorer, monkeypatch
):
    _complete(match, scorer)
    real_recover = MatchResultAPIView._recover_after_cas_miss

    def archive_before_recovery(self, tok, current, sub):
        _archive(current)
        return real_recover(self, tok, current, sub)

    monkeypatch.setattr(MatchResultAPIView, "_recover_after_cas_miss", archive_before_recovery)
    response = submit()
    assert response.status_code == 200
    assert response.json()["propagation_failed"] is True
    token.refresh_from_db()
    assert token.consumed_at is not None
    assert ResultSubmission.objects.filter(token=token).count() == 1


def test_cas_miss_rechecks_a_concurrent_same_key_winner(submit, token, monkeypatch):
    def lose_to_different_payload(**kwargs):
        _store(token, _request_hash(9, 9, ""))
        return False

    monkeypatch.setattr(api_views, "commit_match_result_cas", lose_to_different_payload)
    resp = submit(home_goals=1, away_goals=0)
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


# -- actual_modules reconciliation ---------------------------------------------------


@pytest.fixture
def modules(match):
    """Profile fielding two robots; robot 1 on each side has one comm module."""
    tournament = match.stage.league.tournament
    LeagueInspectionFactory(league=match.stage.league, robots_per_team=2)
    home = ModuleFactory(
        tournament=tournament,
        robot=RobotFactory(team=match.home_team, number=1),
        mac_address=OLD_MAC,
    )
    away = ModuleFactory(
        tournament=tournament,
        robot=RobotFactory(team=match.away_team, number=1),
        mac_address=OTHER_MAC,
    )
    return home, away


@pytest.fixture
def reasons(caplog):
    caplog.set_level(logging.INFO, logger="soccer.api.views")

    def collect():
        return [r.reason for r in caplog.records if r.name == "soccer.api.views"]

    return collect


def test_reported_mac_updates_the_comm_module(submit, match, modules, reasons):
    resp = submit(actual_modules=_modules_report())
    assert resp.status_code == 200
    modules[0].refresh_from_db()
    assert modules[0].mac_address == NEW_MAC
    assert "applied" in reasons()


def test_reconciled_mac_is_audited_as_coming_from_the_referee_app(
    submit, match, modules, token, scorer
):
    assert submit(actual_modules=_modules_report()).status_code == 200
    entry = LogEntry.objects.get_for_object(modules[0]).latest("id")
    assert entry.changes_dict["mac_address"] == [OLD_MAC, NEW_MAC]
    _assert_from_the_referee_app(entry, token, match, scorer)


@pytest.mark.parametrize(
    "home_rows, expected, absent",
    [
        ([{"robot": "one", "mac": [], "connected": "yes"}], ["skipped_malformed_row"], []),
        ([{"robot": 1, "mac": "not-a-mac", "connected": True}], ["skipped_invalid_mac"], []),
        ([{"robot": 1, "mac": "", "connected": False}], ["skipped_empty_mac"], []),
        ([{"robot": 1, "mac": OTHER_MAC, "connected": True}], ["skipped_duplicate_mac"], []),
        ([{"robot": 1, "mac": OLD_MAC, "connected": True}], ["skipped_unchanged"], []),
        (
            [
                {"robot": 2, "mac": "", "connected": True},
                {"robot": 2, "mac": "not-a-mac", "connected": False},
            ],
            ["skipped_missing_robot", "skipped_missing_robot"],
            ["skipped_empty_mac", "skipped_invalid_mac"],
        ),
    ],
)
def test_bad_rows_are_skipped_without_failing_the_score(
    submit, match, modules, reasons, home_rows, expected, absent
):
    resp = submit(actual_modules={"home": home_rows, "away": []})
    assert resp.status_code == 200
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    home, away = modules
    home.refresh_from_db()
    away.refresh_from_db()
    assert (home.mac_address, away.mac_address) == (OLD_MAC, OTHER_MAC)
    logged = reasons()
    assert [r for r in logged if r in expected] == expected
    assert not set(absent) & set(logged)
    assert "skipped_save_error" not in logged


def test_missing_ambiguous_and_unfielded_modules_are_skipped(submit, match, modules, reasons):
    home = modules[0]
    RobotFactory(team=match.home_team, number=2)
    ModuleFactory(tournament=home.tournament, robot=home.robot, mac_address="AA:BB:CC:DD:EE:03")
    resp = submit(
        actual_modules={
            "home": [
                {"robot": 1, "mac": NEW_MAC, "connected": True},
                {"robot": 2, "mac": "AA:BB:CC:DD:EF:02", "connected": False},
                {"robot": 3, "mac": "AA:BB:CC:DD:EF:03", "connected": False},
            ],
            "away": [],
        }
    )
    assert resp.status_code == 200
    home.refresh_from_db()
    assert home.mac_address == OLD_MAC
    assert reasons()[-3:] == [
        "skipped_ambiguous_module",
        "skipped_no_module",
        "skipped_unfielded_robot",
    ]


def test_rows_beyond_the_per_side_cap_are_dropped(submit, match, modules, reasons, caplog):
    accepted = {"robot": 1, "mac": NEW_MAC, "connected": True}
    home_rows = [
        *([accepted] * 32),
        {"robot": 1, "mac": "AA:BB:CC:DD:EF:02", "connected": True},
        {"robot": "one", "mac": [], "connected": "yes"},
    ]
    resp = submit(actual_modules={"home": home_rows, "away": []})
    assert resp.status_code == 200
    modules[0].refresh_from_db()
    assert modules[0].mac_address == NEW_MAC
    logged = reasons()
    assert logged.count("skipped_too_many_rows") == 1
    assert "skipped_malformed_row" not in logged
    overflow = [r for r in caplog.records if getattr(r, "reason", None) == "skipped_too_many_rows"]
    assert overflow[0].side == "home"


@pytest.mark.parametrize("later_by", ["sequence", "scheduled_start"])
def test_report_older_than_a_later_submitted_match_is_skipped(
    submit, match, modules, reasons, later_by
):
    later = {"sequence": match.sequence + 1, "scheduled_start": match.scheduled_start}
    if later_by == "scheduled_start":
        start = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.UTC)
        match.sequence, match.code, match.scheduled_start = 10, "", start
        match.save(update_fields=["sequence", "code", "scheduled_start", "updated_at"])
        later = {"sequence": 1, "scheduled_start": start + dt.timedelta(hours=1)}
    later_match = MatchFactory(
        stage=match.stage,
        home_team=match.home_team,
        away_team=TeamFactory(league=match.stage.league),
        **later,
    )
    _store(mint_scorer_token(later_match)[0], "later-hash", key="later")

    resp = submit(actual_modules=_modules_report())
    assert resp.status_code == 200
    modules[0].refresh_from_db()
    assert modules[0].mac_address == OLD_MAC
    assert "skipped_stale_report" in reasons()


def test_replay_does_not_reconcile_again(submit, modules):
    home = modules[0]
    assert submit(actual_modules=_modules_report()).status_code == 200
    home.mac_address = "AA:BB:CC:DD:EF:02"
    home.save(update_fields=["mac_address", "updated_at"])
    assert submit(actual_modules=_modules_report()).status_code == 200
    home.refresh_from_db()
    assert home.mac_address == "AA:BB:CC:DD:EF:02"


def test_record_race_rechecks_the_hash_before_reconciling(submit, modules, monkeypatch):
    def record_other_payload(self, token, idem, req_hash, status, out):
        other_hash = _request_hash(
            2,
            1,
            "",
            actual_modules_present=True,
            actual_modules=_modules_report("AA:BB:CC:DD:EF:02"),
        )
        prior = _store(token, other_hash, {"ok": True, "winner": "other"}, key=idem)
        return prior, True

    monkeypatch.setattr(MatchResultAPIView, "_record", record_other_payload)
    resp = submit(actual_modules=_modules_report())
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"
    modules[0].refresh_from_db()
    assert modules[0].mac_address == OLD_MAC


def test_reconciliation_crash_still_returns_success(submit, modules, monkeypatch):
    def crash(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(reconcile, "reconcile_actual_modules", crash)
    resp = submit(actual_modules=_modules_report())
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    modules[0].refresh_from_db()
    assert modules[0].mac_address == OLD_MAC


# -- revocation ------------------------------------------------------------------------


def _revoke(token):
    MatchCapabilityToken.objects.filter(pk=token.pk).update(revoked_at=timezone.now())


def _assert_unauthorized(resp):
    assert resp.status_code == 401
    assert resp.json() == {"ok": False, "reason": "unauthorized"}


@pytest.mark.parametrize("replay", [True])
def test_revoked_after_auth_is_refused_and_replays_are_cut_off(
    submit, match, token, monkeypatch, replay
):
    if replay:
        assert submit().status_code == 200
    real_auth = api_views.authenticate_capability_token

    def revoke_after_auth(request):
        authed = real_auth(request)
        _revoke(authed)
        return authed

    monkeypatch.setattr(api_views, "authenticate_capability_token", revoke_after_auth)
    _assert_unauthorized(submit())
    match.refresh_from_db()
    assert (match.status == Match.Status.COMPLETED) is replay
    assert ResultSubmission.objects.filter(token=token).count() == int(replay)


def test_revoked_before_the_commit_writes_nothing(submit, match, token, monkeypatch):
    real_validate = api_views.shadow_validate_match_payload

    def revoke_then_validate(m, payload):
        _revoke(token)
        return real_validate(m, payload)

    monkeypatch.setattr(api_views, "shadow_validate_match_payload", revoke_then_validate)
    _assert_unauthorized(submit())
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    token.refresh_from_db()
    assert token.consumed_at is None
    assert not ResultSubmission.objects.filter(token=token).exists()


def test_revocation_losing_the_commit_race_keeps_the_accepted_result(
    submit, match, token, monkeypatch
):
    real_cas = api_views.commit_match_result_cas

    def commit_then_revoke(**kwargs):
        committed = real_cas(**kwargs)
        _revoke(token)
        return committed

    monkeypatch.setattr(api_views, "commit_match_result_cas", commit_then_revoke)
    assert submit().status_code == 200
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    token.refresh_from_db()
    assert token.consumed_at is not None
    assert ResultSubmission.objects.filter(token=token).count() == 1
    _assert_unauthorized(submit())


def test_recovery_refuses_a_revoked_token_before_propagating(
    submit, match, token, scorer, monkeypatch
):
    _complete(match, scorer)
    real_replay = MatchResultAPIView._replay_response
    calls = []

    def revoke_after_second_check(self, tok, sub):
        response = real_replay(self, tok, sub)
        calls.append(1)
        if len(calls) == 2:  # the check right after the CAS miss
            _revoke(tok)
        return response

    monkeypatch.setattr(MatchResultAPIView, "_replay_response", revoke_after_second_check)
    propagated = []
    monkeypatch.setattr(
        api_views,
        "resolve_downstream_placeholders_best_effort",
        lambda *a, **k: propagated.append(1) or True,
    )
    _assert_unauthorized(submit())
    assert propagated == []
    token.refresh_from_db()
    assert token.consumed_at is None
    assert not ResultSubmission.objects.filter(token=token).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores select_for_update.")
class TestRevocationLocks:
    """Real row-lock ordering between the result API and the revoke view."""

    @staticmethod
    def _thread(results, fn):
        def run():
            try:
                results.append(fn())
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    @staticmethod
    def _signal(monkeypatch, owner, name, *, before=False):
        """Set an event when ``owner.name`` is entered (``before``) or has returned."""
        reached, real = threading.Event(), getattr(owner, name)

        def wrapper(*args, **kwargs):
            if before:
                reached.set()
            result = real(*args, **kwargs)
            reached.set()
            return result

        monkeypatch.setattr(owner, name, wrapper)
        return reached

    def test_submission_waits_for_an_uncommitted_revocation(
        self, submit, match, token, monkeypatch
    ):
        authenticated = self._signal(monkeypatch, api_views, "authenticate_capability_token")
        results = []
        with transaction.atomic():
            # What the revoke view holds until it commits. The submission authenticates
            # against the still-unrevoked row, then must block on the lock.
            MatchCapabilityToken.objects.select_for_update().get(pk=token.pk)
            _revoke(token)
            thread = self._thread(results, lambda: submit().status_code)
            assert authenticated.wait(timeout=30)
            thread.join(timeout=1)
            assert thread.is_alive()
        thread.join(timeout=10)
        assert results == [401]
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    def test_revocation_waits_for_an_in_flight_commit(self, submit, match, token, monkeypatch):
        in_commit, release = threading.Event(), threading.Event()
        real_cas = api_views.commit_match_result_cas

        def slow_commit(**kwargs):
            in_commit.set()
            release.wait(timeout=30)
            return real_cas(**kwargs)

        monkeypatch.setattr(api_views, "commit_match_result_cas", slow_commit)
        # Entered, not returned: the revoke view takes the tournament row first (#213),
        # which the in-flight commit holds, so it waits there rather than on the tokens.
        league_locked = self._signal(
            monkeypatch, match_edit, "_lock_league_for_tokens", before=True
        )
        host = Client()
        host.force_login(UserFactory(is_superuser=True))
        url = reverse(
            "soccer:match_referee_app_revoke",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )
        submitted, revoked = [], []
        submit_thread = self._thread(submitted, lambda: submit().status_code)
        assert in_commit.wait(timeout=30)
        revoke_thread = self._thread(revoked, lambda: host.post(url).status_code)
        assert league_locked.wait(timeout=30)
        revoke_thread.join(timeout=1)
        assert revoke_thread.is_alive()
        release.set()
        submit_thread.join(timeout=10)
        revoke_thread.join(timeout=10)
        assert (submitted, revoked) == ([200], [302])
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        token.refresh_from_db()
        assert token.consumed_at is not None
        assert token.revoked_at is not None

    def test_recovery_and_revocation_do_not_deadlock(
        self, submit, match, token, scorer, monkeypatch
    ):
        _complete(match, scorer)
        at_propagation, tournament_locked = threading.Event(), threading.Event()
        real_propagate = api_views.resolve_downstream_placeholders_best_effort
        real_lock = match_edit._lock_league_for_tokens

        def gated_propagate(*args, **kwargs):
            at_propagation.set()
            # Before the fix, revoke can take the tournament while recovery holds
            # the token. With consistent ordering it waits until recovery finishes.
            tournament_locked.wait(timeout=5)
            return real_propagate(*args, **kwargs)

        def signal_tournament_locked(*args, **kwargs):
            result = real_lock(*args, **kwargs)
            tournament_locked.set()
            return result

        monkeypatch.setattr(
            api_views, "resolve_downstream_placeholders_best_effort", gated_propagate
        )
        monkeypatch.setattr(match_edit, "_lock_league_for_tokens", signal_tournament_locked)
        host = Client()
        host.force_login(UserFactory(is_superuser=True))
        url = reverse(
            "soccer:match_referee_app_revoke",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )
        responses, errors = [], []

        def recover():
            try:
                responses.append(submit())
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()

        thread = threading.Thread(target=recover)
        thread.start()
        try:
            assert at_propagation.wait(timeout=30)
            try:
                revoke = host.post(url)
            except Exception as exc:
                errors.append(exc)
        finally:
            thread.join(timeout=30)
        assert not thread.is_alive()
        assert errors == []
        assert revoke.status_code == 302
        assert len(responses) == 1
        assert responses[0].status_code == 200
        assert responses[0].json()["propagation_failed"] is False
        token.refresh_from_db()
        assert token.consumed_at is not None
        assert token.revoked_at is not None

    def test_mint_waits_for_the_league_lock(self, match, monkeypatch):
        entered = self._signal(monkeypatch, match_edit, "_lock_league_for_tokens", before=True)
        host = Client()
        host.force_login(UserFactory(is_superuser=True))
        url = reverse(
            "soccer:match_referee_app",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )
        results = []
        with transaction.atomic():
            # Held by the revoke view for its whole sweep.
            League.objects.select_for_update().get(pk=match.stage.league_id)
            thread = self._thread(results, lambda: host.post(url).status_code)
            assert entered.wait(timeout=30)
            thread.join(timeout=1)
            assert thread.is_alive()
        thread.join(timeout=10)
        assert results == [200]
        assert MatchCapabilityToken.objects.filter(match=match).count() == 1


def test_score_at_the_goal_cap_saves_with_a_warning(submit, match):
    # #433: not blocking; the app can ask the referee whether the score was already cut down.
    resp = submit(home_goals=13, away_goals=3)
    assert resp.status_code == 200
    assert [w["code"] for w in resp.json()["warnings"]] == ["at_cap"]
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (13, 3)


@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ("2026-11-03T14:05:09+01:00", dt.datetime(2026, 11, 3, 13, 5, 9, tzinfo=dt.UTC)),
        ("2026-11-03T13:05:09", None),  # no offset
        ("yesterday", None),
        (12345, None),
    ],
)
def test_device_time_is_stored_when_valid_and_ignored_otherwise(submit, match, sent, stored):
    resp = submit(device_submitted_at=sent)
    assert resp.status_code == 200
    match.refresh_from_db()
    assert match.device_submitted_at == stored
    assert match.reported_at is not None
    entry = LogEntry.objects.filter(object_pk=str(match.pk), changes__has_key="status").first()
    assert (entry is not None) and (
        ("device_submitted_at" in entry.changes) == (stored is not None)
    )


def test_a_retry_with_another_device_time_is_the_same_replay(submit, match):
    assert submit(device_submitted_at="2026-11-03T13:05:09Z").status_code == 200
    assert submit(device_submitted_at="2026-11-03T13:09:00Z").status_code == 200


def test_metrics_distinguish_committed_result_replay_and_conflict(
    submit, django_capture_on_commit_callbacks
):
    def counts():
        return (
            REGISTRY.get_sample_value("rcj_match_writes_total"),
            REGISTRY.get_sample_value("rcj_idempotency_replays_total"),
        )

    writes, replays = counts()
    with django_capture_on_commit_callbacks(execute=True):
        assert submit().status_code == 200
        assert counts() == (writes, replays)
    assert counts() == (writes + 1, replays)
    assert submit().status_code == 200
    assert submit(home_goals=3).status_code == 409
    assert counts() == (writes + 1, replays + 1)
