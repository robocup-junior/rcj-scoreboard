import datetime as dt
import logging

import pytest
from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from core.models import Tournament
from core.tests.factories import TeamFactory, UserFactory
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.api import reconcile
from soccer.api import views as api_views
from soccer.api.views import MatchResultAPIView, _legacy_request_hash, _request_hash
from soccer.models import KeptResult, Match, MatchCapabilityToken, ResultSubmission
from soccer.services import kept_results
from soccer.tests.factories import MatchFactory, ModuleFactory
from soccer.tests.referee_api_helpers import make_submit, mint_scorer_token
from tests.audit_guard import unlogged_writes
from tests.helpers import entry_markers
from tests.world import module_world

pytestmark = pytest.mark.django_db

OLD_MAC, OTHER_MAC, NEW_MAC = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EF:01"


def _build():
    """One match and its minted scorer token; built once per module, each test gets a copy."""
    match = MatchFactory()
    return match, mint_scorer_token(match)


def _build_with_modules():
    """The same, with a profile fielding two robots (robot 1 on each side has one comm module)."""
    match, minted = _build()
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
    return match, minted, (home, away)


world = module_world(_build)
modules_world = module_world(_build_with_modules)


@pytest.fixture
def match(world):
    return world[0]


@pytest.fixture
def minted(world):
    return world[1]


@pytest.fixture
def token(minted):
    return minted[0]


@pytest.fixture
def scorer(minted):
    return minted[2]


@pytest.fixture
def submit(client, match, minted):
    """POST a 2:1 result under key ``k1`` at the match's in-memory version; kwargs override."""
    return make_submit(client, match, minted)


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

    first, replayed = view._record(token, "k1", request_hash, 200, {"n": 1}, saved_at=None)
    assert not replayed and first.idempotency_key == "k1"
    replay, replayed = view._record(token, "k1", request_hash, 200, {"n": 2}, saved_at=None)
    assert replayed and replay == first
    assert (replay.response_status, replay.response_body) == (200, {"n": 1})
    assert view._record(token, "k2", request_hash, 200, {"n": 3}, saved_at=None) is None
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
        "kept": True,
    }
    assert match.home_team_id == replacement.pk
    # The phone may have shown the old team, so nobody knows whose goals they are.
    assert KeptResult.objects.get().teams_changed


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
        "kept": True,
    }
    assert not ResultSubmission.objects.filter(token=token).exists()
    token.refresh_from_db()
    assert token.consumed_at is None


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


# -- refused results that are kept for the committee ------------------------------------


def _set(row, **values):
    with unlogged_writes("test data: what happened before the result came"):
        type(row).objects.filter(pk=row.pk).update(**values)


def _expire(token, **values):
    _set(token, expires_at=timezone.now() - dt.timedelta(minutes=1), **values)


def _refused_because(why, match, token):
    status = Match.Status
    if why == "has_result":
        _set(match, status=status.COMPLETED, home_goals=1, away_goals=1, version=9)
    elif why in ("cancelled", "forfeited"):
        _set(match, status=why)
    elif why == "changed":
        _set(match, version=9)
    elif why == "link_used":
        _set(token, consumed_at=timezone.now())
    elif why == "draw":
        _set(match.stage, stage_type="single_elim")
    elif why == "link_expired":
        _expire(token)


@pytest.mark.parametrize(
    ("case", "status", "reason", "why"),
    [
        ("has_result", 409, "terminal", "has_result"),
        ("cancelled", 422, "invalid", "closed"),
        ("forfeited", 422, "invalid", "closed"),
        ("changed", 409, "conflict", "changed"),
        ("link_used", 409, "consumed", "link_used"),
        ("draw", 422, "invalid", "draw"),
        ("link_expired", 401, "unauthorized", "link_expired"),
    ],
)
def test_a_refused_result_is_kept_once(submit, match, token, scorer, case, status, reason, why):
    _refused_because(case, match, token)
    sent = {
        "version": match.version,
        "home_goals": 2,
        "away_goals": 2,
        "comment": "The clock stopped",
        "comment_teams": [match.away_team_id, 10**20],
        "home_confirmed": True,
        "device_submitted_at": "2026-11-03T14:05:09+01:00",
    }
    for _ in range(2):  # a retry has the same key
        resp = submit(**sent)
        body = resp.json()
        assert (resp.status_code, body["reason"], body["kept"]) == (status, reason, True)
        if status == 401:  # an expired link reads nothing about the match
            assert body == {"ok": False, "reason": reason, "kept": True}
            continue
        match.refresh_from_db()
        assert {**body["current"], "reported_by": None} == {
            "status": match.status,
            "home_goals": match.home_goals,
            "away_goals": match.away_goals,
            "version": match.version,
            "reported_by": None,
        }
    kept = KeptResult.objects.get()
    assert (kept.match_id, kept.token_id, kept.sent_by_id) == (match.pk, token.pk, scorer.pk)
    assert (kept.score, kept.comment) == ("2:2", "The clock stopped")
    assert kept.comment_team_ids == [match.away_team_id]
    assert (kept.home_confirmed, kept.away_confirmed) == (True, False)
    assert kept.device_submitted_at == dt.datetime(2026, 11, 3, 13, 5, 9, tzinfo=dt.UTC)
    assert (kept.why, kept.state, kept.teams_changed) == (why, "waiting", False)
    # The key again with other scores is not what was kept.
    assert "kept" not in submit(**{**sent, "home_goals": 7}).json()


def test_a_kept_result_survives_the_rollback_of_the_refused_write(submit, match, monkeypatch):
    def fail(**kwargs):
        Match.objects.filter(pk=match.pk).update(comment="half written")
        transaction.set_rollback(True)
        return False

    monkeypatch.setattr(api_views, "commit_match_result_cas", fail)
    assert submit().json()["reason"] == "conflict"
    match.refresh_from_db()
    assert match.comment == ""
    assert KeptResult.objects.get().score == "2:1"


@pytest.mark.parametrize(
    ("change", "fields", "status"),
    [
        (lambda match, token: _revoke(token), {}, 401),
        (lambda match, token: _set(token.created_by, is_active=False), {}, 401),
        (lambda match, token: _archive(match), {}, 423),
        (lambda match, token: (_archive(match), _expire(token)), {}, 401),
        # Its day is over: it takes no live events any more either.
        (
            lambda match, token: _expire(token, created_at=timezone.now() - dt.timedelta(days=2)),
            {},
            401,
        ),
        (lambda match, token: None, {"home_goals": -1}, 422),
        (lambda match, token: _expire(token), {"home_goals": -1}, 401),
        # It became the result; the committee corrected it since.
        (
            lambda match, token: (_store(token, _request_hash(2, 1, "")), _expire(token)),
            {},
            401,
        ),
    ],
    ids=[
        "revoked",
        "lost-the-right",
        "archived",
        "archived-and-expired",
        "day-over",
        "malformed",
        "malformed-and-expired",
        "saved-before",
    ],
)
def test_what_is_not_kept(submit, match, token, change, fields, status):
    change(match, token)
    resp = submit(**fields)
    assert resp.status_code == status
    assert not {"kept", "current"} & set(resp.json())
    assert not KeptResult.objects.exists()


def test_the_newest_result_of_a_link_counts(submit, match, token, monkeypatch):
    _set(match.stage, stage_type="single_elim")
    monkeypatch.setattr(kept_results, "MAX_PER_LINK", 2)

    def states():
        return list(KeptResult.objects.values_list("idempotency_key", "state"))

    for key in ("k1", "k2"):
        assert submit(home_goals=1, idempotency_key=key).json()["kept"]
    assert states() == [("k1", "earlier"), ("k2", "waiting")]
    assert submit(home_goals=1, idempotency_key="k1").json()["kept"]  # a retry changes nothing
    assert states() == [("k1", "earlier"), ("k2", "waiting")]
    # Past the limit the newest is kept and the oldest makes room, unless somebody decided on it.
    assert submit(home_goals=1, idempotency_key="k3").json()["kept"]
    assert states() == [("k2", "earlier"), ("k3", "waiting")]
    _set(KeptResult.objects.get(idempotency_key="k2"), decided_at=timezone.now())
    for key in ("k4", "k5"):
        assert submit(home_goals=1, idempotency_key=key).json()["kept"]
    assert states() == [("k2", "earlier"), ("k4", "earlier"), ("k5", "waiting")]
    # The corrected one becomes the result: nothing is left to decide.
    assert submit(idempotency_key="k6").status_code == 200
    assert "waiting" not in dict(states()).values()
    other = make_submit(submit.client, match, mint_scorer_token(match))
    assert other().json()["kept"]
    assert states()[-1] == ("k1", "same")


def test_an_expired_link_leaves_little(submit, match, token, monkeypatch):
    monkeypatch.setattr(kept_results, "MAX_AFTER_EXPIRY", 2)
    comment = "x" * 600
    _set(match, version=9)
    assert submit(version=0, comment=comment, idempotency_key="live").json()["kept"]
    _expire(token)
    for key in ("k1", "k2", "k3"):
        assert submit(comment=comment, idempotency_key=key).json()["kept"]
    # A retry of either kind is still recognised.
    for key in ("live", "k3"):
        assert submit(comment=comment, idempotency_key=key).json()["kept"]
    rows = KeptResult.objects.values_list("idempotency_key", "state", "comment")
    assert [(key, state, len(text)) for key, state, text in rows] == [
        ("live", "earlier", 600),
        ("k2", "earlier", 500),
        ("k3", "waiting", 500),
    ]


@pytest.mark.parametrize(
    ("refused", "state"), [("before_the_save", "earlier"), ("after_the_save", "waiting")]
)
def test_late_bookkeeping_leaves_what_came_after_the_saved_result(
    submit, match, scorer, refused, state
):
    # The result was saved, but the request ended before it was recorded; the retry records it.
    def send_refused():
        assert submit(home_goals=3, version=99, idempotency_key="k2").json()["kept"]

    if refused == "before_the_save":
        send_refused()
    _complete(match, scorer, reported_at=timezone.now())
    if refused == "after_the_save":
        send_refused()
    assert submit().status_code == 200
    assert KeptResult.objects.get().state == state


@pytest.mark.parametrize(
    ("field", "text"),
    [("idempotency_key", "k\x00"), ("idempotency_key", "k\ud800"), ("comment", "a \udfff")],
)
def test_text_that_cannot_be_stored_is_malformed(submit, match, token, field, text):
    resp = submit(**{field: text})
    assert resp.status_code == 422 and list(resp.json()["errors"]) == [field]
    _expire(token)
    resp = submit(**{field: text})
    assert (resp.status_code, resp.json()) == (401, {"ok": False, "reason": "unauthorized"})
    assert not KeptResult.objects.exists()


# -- actual_modules reconciliation ---------------------------------------------------


class TestActualModules:
    """The profile and comm modules this class adds are not in the plain module world."""

    @pytest.fixture
    def world(self, modules_world):
        return modules_world

    @pytest.fixture
    def modules(self, world):
        return world[2]

    @pytest.fixture
    def reasons(self, caplog):
        caplog.set_level(logging.INFO, logger="soccer.api.views")

        def collect():
            return [r.reason for r in caplog.records if r.name == "soccer.api.views"]

        return collect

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
        self, submit, match, modules, reasons, home_rows, expected, absent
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

    def test_missing_ambiguous_and_unfielded_modules_are_skipped(
        self, submit, match, modules, reasons
    ):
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

    def test_rows_beyond_the_per_side_cap_are_dropped(
        self, submit, match, modules, reasons, caplog
    ):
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
        overflow = [
            r for r in caplog.records if getattr(r, "reason", None) == "skipped_too_many_rows"
        ]
        assert overflow[0].side == "home"

    @pytest.mark.parametrize("later_by", ["sequence", "scheduled_start"])
    def test_report_older_than_a_later_submitted_match_is_skipped(
        self, submit, match, modules, reasons, later_by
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

    def test_record_race_rechecks_the_hash_before_reconciling(self, submit, modules, monkeypatch):
        def record_other_payload(self, token, idem, req_hash, status, out, *, saved_at):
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

    def test_reconciliation_crash_still_returns_success(self, submit, modules, monkeypatch):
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

    def revoke_after_auth(request, **kwargs):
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
