# soccer/tests/test_api_match_result.py
import datetime as dt
import logging

import pytest
from django.db.models import F
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match, MatchCapabilityToken, ResultSubmission
from soccer.tests.factories import (
    LeagueInspectionProfileFactory,
    MatchFactory,
    ModuleFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db

URL = None  # resolved per test via reverse


def _setup():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return match, token, raw, editor


def _post(client, raw, body):
    return client.post(
        reverse("soccer_api:match_result"),
        data=body,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )


def _api_log_reasons(caplog):
    return [record.reason for record in caplog.records if record.name == "soccer.api.views"]


def test_happy_path_completes_match(client):
    match, token, raw, editor = _setup()
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["home_goals"] == 2
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert match.reported_by_id == editor.pk
    token.refresh_from_db()
    assert token.consumed_at is not None


def test_replay_same_key_returns_original_200(client):
    match, token, raw, _ = _setup()
    body = {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"}
    first = _post(client, raw, body)
    second = _post(client, raw, body)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert ResultSubmission.objects.filter(token=token, idempotency_key="k1").count() == 1


def test_same_key_different_payload_is_409_reuse(client):
    match, _token, raw, _ = _setup()
    _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 5, "away_goals": 5, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_temporary_hotfix_accepts_stale_version_while_scheduled(client):
    match, token, raw, editor = _setup()
    original_version = match.version
    Match.objects.filter(pk=match.pk).update(version=original_version + 1)
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": original_version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["version"] == original_version + 2
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert match.home_goals == 1
    assert match.away_goals == 0
    assert match.reported_by_id == editor.pk
    token.refresh_from_db()
    assert token.consumed_at is not None


def test_temporary_hotfix_preserves_conflict_after_team_reassignment(client):
    match, _token, raw, _editor = _setup()
    original_version = match.version
    replacement = TeamFactory(league=match.stage.league)
    match.home_team = replacement
    match.save(update_fields=["home_team"])
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": original_version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "conflict"
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert match.home_goals is None
    assert match.away_goals is None
    assert match.home_team_id == replacement.pk


def test_temporary_hotfix_skips_audit_entry_with_unparseable_version(client):
    # Regression for the TypeError/ValueError guard in
    # _scheduled_stale_retry_safe: an audit entry whose recorded new
    # version does not int()-parse must be skipped, not blow up the
    # stale-retry classification with an unhandled ValueError (500).
    from auditlog.models import LogEntry

    match, _token, raw, _editor = _setup()
    original_version = match.version
    Match.objects.filter(pk=match.pk).update(version=original_version + 1)
    LogEntry.objects.log_create(
        match,
        action=LogEntry.Action.UPDATE,
        changes={"version": [str(original_version), "not-a-number"]},
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": original_version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def test_host_completed_first_is_terminal(client):
    match, _token, raw, _editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=3, away_goals=3, reported_by=UserFactory()
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "terminal"


def test_recognize_own_committed_write_after_lost_response(client):
    # Simulate: CAS already committed our result, but the ResultSubmission
    # row was never written (crash). A retry must return 200, not 409.
    match, _token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=2, away_goals=1, reported_by=editor
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_missing_idempotency_key_is_422(client):
    match, _token, raw, _ = _setup()
    resp = _post(client, raw, {"home_goals": 1, "away_goals": 0, "version": match.version})
    assert resp.status_code == 422
    assert "idempotency_key" in resp.json()["errors"]


def test_new_key_after_success_on_consumed_token_is_refused(client):
    # After a successful submit the token is consumed; a NEW idempotency key
    # with the same score must be refused (single-use), not accepted as a
    # second 200 "replay" recording another ResultSubmission. The spent token is
    # caught by the pre-CAS consumed-gate -> 409 "consumed".
    match, token, raw, _ = _setup()
    first = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert first.status_code == 200
    match.refresh_from_db()
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k2"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "consumed"
    assert ResultSubmission.objects.filter(token=token).count() == 1


def test_spent_token_cannot_overwrite_reopened_match(client):
    # P1 (Codex PR review): a consumed token must not win the CAS after the match
    # is reopened to SCHEDULED. A fresh idempotency_key at the reopened version
    # must be refused BEFORE the write, leaving the reopened row untouched.
    match, token, raw, _editor = _setup()
    _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    # Host reopens the match: back to SCHEDULED, goals cleared, version bumped.
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.SCHEDULED,
        home_goals=None,
        away_goals=None,
        home_points=None,
        away_points=None,
        version=F("version") + 1,
    )
    match.refresh_from_db()
    resp = _post(
        client,
        raw,
        {"home_goals": 5, "away_goals": 0, "version": match.version, "idempotency_key": "k2"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "consumed"
    match.refresh_from_db()
    # The reopened row was NOT overwritten by the spent token.
    assert match.status == Match.Status.SCHEDULED
    assert match.home_goals is None and match.away_goals is None
    assert ResultSubmission.objects.filter(token=token).count() == 1


def test_recognize_own_write_reruns_propagation(client, monkeypatch):
    # Crash recovery: our token committed the CAS but never finalized, so the
    # match is COMPLETED, consumed_at is still None, and no ResultSubmission
    # exists. The retry must RE-RUN propagation (not hardcode False).
    import soccer.api.views as api_views

    match, token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=2, away_goals=1, reported_by=editor
    )
    monkeypatch.setattr(
        api_views, "resolve_downstream_placeholders_best_effort", lambda *a, **k: False
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    # propagation_failed reflects the (patched) resolver return, proving it ran.
    assert resp.json()["propagation_failed"] is True
    token.refresh_from_db()
    assert token.consumed_at is not None


def test_recovery_does_not_claim_host_completion(client):
    # The match was completed by a DIFFERENT user (a Host, by hand) while the
    # token was never consumed. recognize-own-write must NOT fire (reporter
    # differs) — the referee's late write is terminal, never claiming the Host's.
    match, _token, raw, _ = _setup()
    host = UserFactory()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=2, away_goals=1, reported_by=host
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "terminal"


def test_no_token_is_401(client):
    # Spec §9: 401 on both GET and POST when unauthenticated.
    resp = client.post(reverse("soccer_api:match_result"), data={}, content_type="application/json")
    assert resp.status_code == 401
    assert resp.json()["reason"] == "unauthorized"


def test_result_rate_limited(client, monkeypatch):
    # Mirror the GET 429 test: inject request.limited=True before the real post.
    from soccer.api.views import MatchResultAPIView

    original_post = MatchResultAPIView.post

    def post_with_limited(self, request, *args, **kwargs):
        request.limited = True
        return original_post(self, request, *args, **kwargs)

    monkeypatch.setattr(MatchResultAPIView, "post", post_with_limited)
    resp = client.post(reverse("soccer_api:match_result"), data={}, content_type="application/json")
    assert resp.status_code == 429
    assert resp.json()["reason"] == "rate_limited"


def test_cas_miss_same_key_different_payload_is_reuse(client, monkeypatch):
    # A concurrent same-key request with a DIFFERENT payload: the winner records
    # the key between our top-of-handler lookup and the CAS-miss re-check. The
    # re-check must repeat the hash comparison and return 409 reuse, not a 200.
    import soccer.api.views as api_views
    from soccer.api.views import _request_hash

    match, token, raw, _ = _setup()

    def fake_cas(*args, **kwargs):
        # Simulate the concurrent winner inserting the row with a DIFFERENT hash.
        ResultSubmission.objects.create(
            token=token,
            idempotency_key="k1",
            request_hash=_request_hash(9, 9, ""),
            response_status=200,
            response_body={"ok": True},
        )
        return False  # our CAS misses

    monkeypatch.setattr(api_views, "commit_match_result_cas", fake_cas)
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_new_key_on_db_consumed_token_does_not_double_record(client):
    # Token already consumed in the DB with one ResultSubmission (single-use).
    # A new key with the same score must be refused (terminal), never a second
    # ResultSubmission — even though the in-memory token would look unconsumed.
    match, token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=2, away_goals=1, reported_by=editor
    )
    token.consumed_at = token.expires_at
    token.save(update_fields=["consumed_at"])
    ResultSubmission.objects.create(
        token=token,
        idempotency_key="k1",
        request_hash="x",
        response_status=200,
        response_body={"ok": True},
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k2"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "consumed"
    assert ResultSubmission.objects.filter(token=token).count() == 1


def test_happy_path_records_auditlog_actor(client):
    # Spec §9: the auditlog actor for the write is token.created_by.
    from auditlog.models import LogEntry

    match, _token, raw, editor = _setup()
    _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"},
    )
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).order_by("-id").first()
    assert entry is not None
    assert entry.actor_id == editor.pk


@pytest.mark.parametrize("bad_comment", [False, 0, [], {}])
def test_falsey_nonstring_comment_is_422(client, bad_comment):
    # A falsey non-string comment must be rejected, not coerced to "" and
    # committed (which would also collide with a genuinely-empty comment hash).
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 1,
            "away_goals": 0,
            "version": match.version,
            "idempotency_key": "k1",
            "comment": bad_comment,
        },
    )
    assert resp.status_code == 422
    assert "comment" in resp.json()["errors"]
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def test_confirmations_accepted_and_stored(client):
    # Both teams agreed: the two booleans are accepted, persisted on the Match,
    # and reflected back in the success body.
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
            "away_confirmed": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["home_confirmed"] is True
    assert body["away_confirmed"] is True
    match.refresh_from_db()
    assert match.home_confirmed is True
    assert match.away_confirmed is True


def test_confirmations_absent_default_false(client):
    # Existing clients send no confirmation fields: both default to False and are
    # surfaced as False in the response.
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["home_confirmed"] is False
    assert body["away_confirmed"] is False
    match.refresh_from_db()
    assert match.home_confirmed is False
    assert match.away_confirmed is False


def test_one_team_confirmed(client):
    # A disagreeing team is submitted unconfirmed; the other is confirmed.
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 3,
            "away_goals": 0,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
            "away_confirmed": False,
        },
    )
    assert resp.status_code == 200
    match.refresh_from_db()
    assert match.home_confirmed is True
    assert match.away_confirmed is False


@pytest.mark.parametrize("field", ["home_confirmed", "away_confirmed"])
@pytest.mark.parametrize("bad_value", [0, 1, "true", "false", [], {}])
def test_nonbool_confirmation_is_422(client, field, bad_value):
    # Strict bool: anything that is not a JSON true/false is rejected, and the
    # match is left untouched (no commit).
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 1,
            "away_goals": 0,
            "version": match.version,
            "idempotency_key": "k1",
            field: bad_value,
        },
    )
    assert resp.status_code == 422
    assert field in resp.json()["errors"]
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def test_identical_retry_with_confirmations_replays(client):
    # Same key, same flags -> the stored 200 is replayed, no second row.
    match, token, raw, _ = _setup()
    body = {
        "home_goals": 2,
        "away_goals": 1,
        "version": match.version,
        "idempotency_key": "k1",
        "home_confirmed": True,
        "away_confirmed": False,
    }
    first = _post(client, raw, body)
    second = _post(client, raw, body)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert ResultSubmission.objects.filter(token=token, idempotency_key="k1").count() == 1


def test_same_key_different_confirmation_is_409_reuse(client):
    # Confirmations are part of the request hash: a same-key resubmit that flips a
    # confirmation flag is a key reuse, not a replay.
    match, _token, raw, _ = _setup()
    _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
            "away_confirmed": True,
        },
    )
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
            "away_confirmed": False,
        },
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_request_hash_unchanged_when_actual_modules_absent():
    from soccer.api.views import _request_hash

    current = _request_hash(2, 1, "", False, False)
    explicit_absent = _request_hash(
        2,
        1,
        "",
        False,
        False,
        actual_modules_present=False,
        actual_modules={"home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": True}]},
    )
    assert explicit_absent == current


def test_same_key_different_actual_modules_is_409_reuse(client):
    match, _token, raw, _ = _setup()
    body = {
        "home_goals": 2,
        "away_goals": 1,
        "version": match.version,
        "idempotency_key": "k1",
        "actual_modules": {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": True}],
            "away": [],
        },
    }
    first = _post(client, raw, body)
    assert first.status_code == 200

    changed = body | {
        "actual_modules": {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:02", "connected": True}],
            "away": [],
        }
    }
    resp = _post(client, raw, changed)
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_malformed_actual_modules_does_not_reject_score(client):
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {"home": [{"robot": "one", "mac": [], "connected": "yes"}]},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def test_retry_of_pre_deploy_actual_modules_submission_replays(client):
    from soccer.api.views import _request_hash

    match, token, raw, _ = _setup()
    stored_hash = _request_hash(2, 1, "", False, False)
    stored_body = {
        "ok": True,
        "code": match.code,
        "home_goals": 2,
        "away_goals": 1,
        "home_points": 3,
        "away_points": 0,
        "home_confirmed": False,
        "away_confirmed": False,
        "version": match.version + 1,
        "propagation_failed": False,
    }
    ResultSubmission.objects.create(
        token=token,
        idempotency_key="k1",
        request_hash=stored_hash,
        response_status=200,
        response_body=stored_body,
    )

    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    assert resp.json() == stored_body
    assert ResultSubmission.objects.filter(token=token, idempotency_key="k1").count() == 1


def _inspection_match_with_modules():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(league=league, robots_per_team=2)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(stage=stage, home_team=home, away_team=away, status=Match.Status.SCHEDULED)
    home_robot = RobotFactory(team=home, number=1)
    away_robot = RobotFactory(team=away, number=1)
    home_module = ModuleFactory(
        tournament=tournament,
        robot=home_robot,
        mac_address="AA:BB:CC:DD:EE:01",
    )
    away_module = ModuleFactory(
        tournament=tournament,
        robot=away_robot,
        mac_address="AA:BB:CC:DD:EE:02",
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return match, raw, home_module, away_module


def test_actual_modules_updates_existing_comm_module_after_score_commit(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:01"


def test_actual_modules_reconciles_on_temporary_stale_version_acceptance(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    original_version = match.version
    Match.objects.filter(pk=match.pk).update(version=original_version + 1)

    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": original_version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )

    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:01"


def test_actual_modules_caps_rows_per_side_without_dropping_score(client, caplog):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    cap = 32
    accepted_mac = "AA:BB:CC:DD:EF:01"
    overflow_mac = "AA:BB:CC:DD:EF:02"
    home_rows = [
        {"robot": 1, "mac": accepted_mac, "connected": True},
        *({"robot": 1, "mac": accepted_mac, "connected": True} for _ in range(cap - 1)),
        {"robot": 1, "mac": overflow_mac, "connected": True},
        {"robot": "one", "mac": [], "connected": "yes"},
    ]

    with caplog.at_level(logging.INFO, logger="soccer.api.views"):
        resp = _post(
            client,
            raw,
            {
                "home_goals": 2,
                "away_goals": 1,
                "version": match.version,
                "idempotency_key": "k1",
                "actual_modules": {
                    "home": home_rows,
                    "away": [],
                },
            },
        )

    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == accepted_mac
    reasons = _api_log_reasons(caplog)
    assert reasons.count("skipped_too_many_rows") == 1
    overflow_logs = [
        record
        for record in caplog.records
        if getattr(record, "reason", None) == "skipped_too_many_rows"
    ]
    assert [getattr(record, "side", None) for record in overflow_logs] == ["home"]
    assert "skipped_malformed_row" not in reasons


def test_actual_modules_skips_stale_report_when_later_played_match_already_submitted(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    later_match = MatchFactory(
        stage=match.stage,
        home_team=match.home_team,
        away_team=TeamFactory(league=match.stage.league),
        sequence=match.sequence + 1,
        scheduled_start=(match.scheduled_start + dt.timedelta(hours=1))
        if match.scheduled_start
        else None,
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=match.stage.league.tournament,
        role=TournamentMembership.Role.EDITOR,
    )
    later_token, _later_raw = MatchCapabilityToken.mint(
        match=later_match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    ResultSubmission.objects.create(
        token=later_token,
        idempotency_key="later",
        request_hash="later-hash",
        response_status=200,
        response_body={"ok": True},
    )

    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_actual_modules_skips_stale_report_for_later_scheduled_match(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    current_start = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.UTC)
    match.sequence = 10
    match.code = ""
    match.scheduled_start = current_start
    match.save(update_fields=["sequence", "code", "scheduled_start", "updated_at"])
    later_match = MatchFactory(
        stage=match.stage,
        home_team=match.home_team,
        away_team=TeamFactory(league=match.stage.league),
        sequence=1,
        scheduled_start=current_start + dt.timedelta(hours=1),
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=match.stage.league.tournament,
        role=TournamentMembership.Role.EDITOR,
    )
    later_token, _later_raw = MatchCapabilityToken.mint(
        match=later_match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    ResultSubmission.objects.create(
        token=later_token,
        idempotency_key="later-scheduled",
        request_hash="later-scheduled-hash",
        response_status=200,
        response_body={"ok": True},
    )

    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )

    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_actual_modules_invalid_mac_logs_invalid_reason(client, caplog):
    match, raw, home_module, _away_module = _inspection_match_with_modules()

    with caplog.at_level(logging.INFO, logger="soccer.api.views"):
        resp = _post(
            client,
            raw,
            {
                "home_goals": 2,
                "away_goals": 1,
                "version": match.version,
                "idempotency_key": "k1",
                "actual_modules": {
                    "home": [{"robot": 1, "mac": "not-a-mac", "connected": True}],
                    "away": [],
                },
            },
        )

    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
    reasons = _api_log_reasons(caplog)
    assert "skipped_invalid_mac" in reasons
    assert "skipped_save_error" not in reasons


def test_actual_modules_missing_robot_takes_precedence_over_bad_mac(client, caplog):
    match, raw, home_module, _away_module = _inspection_match_with_modules()

    with caplog.at_level(logging.INFO, logger="soccer.api.views"):
        resp = _post(
            client,
            raw,
            {
                "home_goals": 2,
                "away_goals": 1,
                "version": match.version,
                "idempotency_key": "k1",
                "actual_modules": {
                    "home": [
                        {"robot": 2, "mac": "", "connected": True},
                        {"robot": 2, "mac": "not-a-mac", "connected": False},
                    ],
                    "away": [],
                },
            },
        )

    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
    reasons = _api_log_reasons(caplog)
    assert reasons.count("skipped_missing_robot") == 2
    assert "skipped_empty_mac" not in reasons
    assert "skipped_invalid_mac" not in reasons


def test_actual_modules_empty_mac_does_not_clear_existing_module(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "", "connected": False}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_actual_modules_duplicate_mac_is_nonfatal_skip(client):
    match, raw, home_module, away_module = _inspection_match_with_modules()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": away_module.mac_address, "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    away_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
    assert away_module.mac_address == "AA:BB:CC:DD:EE:02"


def test_actual_modules_replay_does_not_reconcile_new_body(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    body = {
        "home_goals": 2,
        "away_goals": 1,
        "version": match.version,
        "idempotency_key": "k1",
        "actual_modules": {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
            "away": [],
        },
    }
    first = _post(client, raw, body)
    assert first.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:01"

    # Simulate an operator fixing the module after the first accepted write.
    home_module.mac_address = "AA:BB:CC:DD:EF:02"
    home_module.save(update_fields=["mac_address", "updated_at"])

    replay = _post(client, raw, body)
    assert replay.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:02"


def test_actual_modules_record_race_rechecks_hash_before_reconcile(client, monkeypatch):
    import soccer.api.views as api_views

    match, raw, home_module, _away_module = _inspection_match_with_modules()

    def record_mismatched_modules(self, token, idem, req_hash, status, out):
        other_modules = {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:02", "connected": True}],
            "away": [],
        }
        other_hash = api_views._request_hash(
            2,
            1,
            "",
            False,
            False,
            actual_modules_present=True,
            actual_modules=other_modules,
        )
        prior = ResultSubmission.objects.create(
            token=token,
            idempotency_key=idem,
            request_hash=other_hash,
            response_status=200,
            response_body={"ok": True, "winner": "other"},
        )
        return prior.response_status, prior.response_body, prior

    monkeypatch.setattr(api_views.MatchResultAPIView, "_record", record_mismatched_modules)
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )

    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_actual_modules_missing_and_ambiguous_modules_are_nonfatal(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    # Robot 2 exists because the profile fields two robots, but it has no module.
    RobotFactory(team=match.home_team, number=2)
    ModuleFactory(
        tournament=match.stage.league.tournament,
        robot=home_module.robot,
        mac_address="AA:BB:CC:DD:EE:03",
    )
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [
                    {"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True},
                    {"robot": 2, "mac": "AA:BB:CC:DD:EF:02", "connected": False},
                    {"robot": 3, "mac": "AA:BB:CC:DD:EF:03", "connected": False},
                ],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_actual_modules_reconciliation_exception_still_returns_success(client, monkeypatch):
    import soccer.api.views as api_views

    match, raw, home_module, _away_module = _inspection_match_with_modules()

    def crash(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(api_views, "_reconcile_actual_modules", crash)
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_recovery_rejects_mismatched_confirmation(client):
    # Crash recovery, but the retry flips a confirmation flag (different payload,
    # same idempotency key). Because the flags are part of the request hash, the
    # "recognize our own write" predicate must NOT claim this as a replay — it is
    # a different submission, so the already-COMPLETED match is terminal.
    match, token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED,
        home_goals=2,
        away_goals=1,
        reported_by=editor,
        home_confirmed=False,
        away_confirmed=False,
    )
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
        },
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "terminal"
    assert ResultSubmission.objects.filter(token=token).count() == 0
    token.refresh_from_db()
    assert token.consumed_at is None


def test_recovery_accepts_matching_confirmation(client):
    # Genuine idempotent retry of a committed-but-unrecorded write: the flags
    # match, so recovery fires and the recovered body reflects the stored
    # confirmations (read off the row, not the request).
    match, token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED,
        home_goals=2,
        away_goals=1,
        reported_by=editor,
        home_confirmed=True,
        away_confirmed=False,
    )
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
            "away_confirmed": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["home_confirmed"] is True
    assert body["away_confirmed"] is False
    token.refresh_from_db()
    assert token.consumed_at is not None


def test_confirmations_recorded_in_auditlog(client):
    # The confirmation flags are written via QuerySet.update(), so they only
    # reach the audit diff if listed in MATCH_RESULT_AUDIT_FIELDS. A submit that
    # flips home_confirmed must show up in the LogEntry change-set.
    from auditlog.models import LogEntry

    match, _token, raw, _ = _setup()
    _post(
        client,
        raw,
        {
            "home_goals": 1,
            "away_goals": 0,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
        },
    )
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).order_by("-id").first()
    assert entry is not None
    assert entry.changes_dict["home_confirmed"] == ["False", "True"]


def test_legacy_hash_retry_replays(client):
    # A ResultSubmission written before the confirmation fields existed stored a
    # hash over (home, away, comment) only. A confirmation-free retry of the
    # same key after the upgrade must still replay it, not return 409 — the new
    # default-False fields would otherwise change the hash shape.
    from soccer.api.views import _legacy_request_hash

    match, token, raw, _ = _setup()
    stored_body = {"ok": True, "code": match.code, "home_goals": 2, "away_goals": 1}
    ResultSubmission.objects.create(
        token=token,
        idempotency_key="k1",
        request_hash=_legacy_request_hash(2, 1, ""),
        response_status=200,
        response_body=stored_body,
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    assert resp.json() == stored_body


def test_legacy_hash_retry_with_confirmation_is_409(client):
    # Back-compat must not swallow NEW information: a retry of a legacy row that
    # now carries a confirmation flag is a different submission -> 409 reuse.
    from soccer.api.views import _legacy_request_hash

    match, token, raw, _ = _setup()
    ResultSubmission.objects.create(
        token=token,
        idempotency_key="k1",
        request_hash=_legacy_request_hash(2, 1, ""),
        response_status=200,
        response_body={"ok": True},
    )
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "home_confirmed": True,
        },
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_record_lock_branches(client):
    # Direct unit test of _record's row-locked branches:
    #   1st call  -> consumes token + stores the row, returns (200, body1, row)
    #   same key  -> returns the STORED body1/row (replay under the lock), no 2nd row
    #   diff key  -> None (single-use refusal on a consumed token), no 2nd row
    from soccer.api.views import MatchResultAPIView, _request_hash

    _match, token, _raw, _editor = _setup()
    view = MatchResultAPIView()
    h = _request_hash(2, 1, "")

    first = view._record(token, "k1", h, 200, {"ok": True, "n": 1})
    assert first[:2] == (200, {"ok": True, "n": 1})
    assert isinstance(first[2], ResultSubmission)
    assert first[2].token == token
    assert first[2].idempotency_key == "k1"

    replay = view._record(token, "k1", h, 200, {"ok": True, "n": 2})
    assert replay[:2] == (200, {"ok": True, "n": 1})  # stored body, not the new one
    assert isinstance(replay[2], ResultSubmission)
    assert replay[2].token == token
    assert replay[2].idempotency_key == "k1"
    stored = ResultSubmission.objects.get(token=token, idempotency_key="k1")
    assert first[2] == stored
    assert replay[2] == stored

    refused = view._record(token, "k2", h, 200, {"ok": True, "n": 3})
    assert refused is None  # different key on a consumed token

    assert ResultSubmission.objects.filter(token=token).count() == 1
