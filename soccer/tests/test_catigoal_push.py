"""Tests for the CatiGoal push-back flow (issue #100): auth session, the
match-update POST, payload mapping, and result selection — all without network
(a fake urllib opener / fake session)."""

import pytest
from django.utils import timezone as tz

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from soccer.catigoal.client import CatigoalError
from soccer.catigoal.push import push_results
from soccer.catigoal.write_client import (
    CatigoalAuthError,
    CatigoalSession,
    build_match_update_payload,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

# --------------------------------------------------------------------------- #
# Fake urllib transport
# --------------------------------------------------------------------------- #


class _FakeHeaders:
    def __init__(self, set_cookies):
        self._set_cookies = set_cookies

    def get_all(self, name):
        return self._set_cookies if name.lower() == "set-cookie" else []


class _FakeResp:
    def __init__(self, body="", status=200, set_cookies=None):
        self._body = body.encode()
        self.status = status
        self.headers = _FakeHeaders(set_cookies or [])

    def read(self):
        return self._body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeOpener:
    """Returns queued responses in order and records each Request."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        return self._responses.pop(0)


def _header(req, name):
    for key, value in req.header_items():
        if key.lower() == name.lower():
            return value
    return None


# --------------------------------------------------------------------------- #
# write_client: auth
# --------------------------------------------------------------------------- #


def test_login_success_sets_session():
    opener = _FakeOpener(
        [
            _FakeResp("<form>login</form>", set_cookies=["csrftoken=abc123; Path=/"]),
            _FakeResp("{}", set_cookies=["sessionid=sess999; Path=/"]),
        ]
    )
    s = CatigoalSession(opener=opener).login("user", "pw")
    assert s.is_authenticated
    # First call GET login, second POST credentials carrying the CSRF token.
    get_req, post_req = opener.requests
    assert get_req.get_method() == "GET" and get_req.full_url.endswith("/webapp/login/")
    assert post_req.get_method() == "POST"
    assert b"username=user" in post_req.data and b"csrfmiddlewaretoken=abc123" in post_req.data


def test_login_csrf_from_form_when_no_cookie():
    opener = _FakeOpener(
        [
            _FakeResp('<input name="csrfmiddlewaretoken" value="fromform">'),  # no cookie
            _FakeResp("{}", set_cookies=["sessionid=s; Path=/"]),
        ]
    )
    s = CatigoalSession(opener=opener).login("u", "p")
    assert s.is_authenticated
    assert b"csrfmiddlewaretoken=fromform" in opener.requests[1].data


def test_login_without_sessionid_raises():
    opener = _FakeOpener(
        [
            _FakeResp("<form>", set_cookies=["csrftoken=abc; Path=/"]),
            _FakeResp("bad credentials"),  # no sessionid cookie
        ]
    )
    with pytest.raises(CatigoalAuthError):
        CatigoalSession(opener=opener).login("u", "wrong")


def test_login_missing_credentials_raises():
    with pytest.raises(CatigoalAuthError):
        CatigoalSession(opener=_FakeOpener([])).login("", "")


def test_network_error_is_catigoal_error():
    class Boom:
        def open(self, req, timeout=None):
            raise OSError("connection refused")

    with pytest.raises(CatigoalError):
        CatigoalSession(opener=Boom()).login("u", "p")


# --------------------------------------------------------------------------- #
# write_client: update
# --------------------------------------------------------------------------- #


def test_update_posts_to_match_update_with_csrf():
    opener = _FakeOpener(
        [
            _FakeResp("<form>", set_cookies=["csrftoken=tok; Path=/"]),
            _FakeResp("{}", set_cookies=["sessionid=s; Path=/"]),
            _FakeResp("ok", status=200),
        ]
    )
    s = CatigoalSession(opener=opener).login("u", "p")
    status, _body = s.update_match_result(
        build_match_update_payload(
            match_number=7, home_goals=3, away_goals=1, home_points=3, away_points=0
        )
    )
    assert status == 200
    upd = opener.requests[-1]
    assert upd.full_url.endswith("/webapp/match/update/")
    assert _header(upd, "X-CSRFToken") == "tok"  # CSRF sent as header
    assert b"match_number=7" in upd.data and b"goals1=3" in upd.data and b"goals2=1" in upd.data


def test_build_match_update_payload_mapping():
    assert build_match_update_payload(
        match_number=12, home_goals=2, away_goals=2, home_points=1, away_points=1
    ) == {
        "match_number": 12,
        "goals1": 2,
        "goals2": 2,
        "points1": 1,
        "points2": 1,
    }


# --------------------------------------------------------------------------- #
# push orchestration
# --------------------------------------------------------------------------- #


class _FakeSession:
    is_authenticated = True

    def __init__(self, status=200):
        self.calls = []
        self._status = status

    def update_match_result(self, payload):
        self.calls.append(payload)
        return (self._status, "ok")


def _completed(stage, sequence, number, hg, ag):
    m = MatchFactory(stage=stage, sequence=sequence)
    m.status = Match.Status.COMPLETED
    m.home_goals, m.away_goals = hg, ag
    m.home_points, m.away_points = None, None  # auto-computed on save
    m.reported_by = UserFactory()
    m.reported_at = tz.now()
    m.external_ref = {"catigoal": {"number": number}}
    m.save()
    return m


@pytest.mark.django_db
def test_push_dry_run_selects_only_eligible():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    t = league.tournament
    _completed(stage, 1, 101, 3, 1)  # eligible
    _completed(stage, 2, 102, 0, 5)  # eligible
    MatchFactory(stage=stage, sequence=3)  # scheduled -> skipped
    # a completed match with no CatiGoal number -> skipped (hand-built)
    m = _completed(stage, 4, 0, 2, 2)
    m.external_ref = {}
    m.save()

    report = push_results(t, dry_run=True)
    s = report.summary()
    assert s["pushed"] == 2 and s["failed"] == 0
    assert s["skipped"] >= 2
    assert {i.number for i in report.pushed} == {101, 102}


@pytest.mark.django_db
def test_push_skips_byes():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    bye = Match(
        stage=stage,
        sequence=1,
        home_team=home,
        is_bye=True,
        reported_by=UserFactory(),
        reported_at=tz.now(),
        external_ref={"catigoal": {"number": 200}},
    )
    bye.save()
    report = push_results(league.tournament, dry_run=True)
    assert report.summary()["pushed"] == 0


@pytest.mark.django_db
def test_push_live_calls_session_and_reports():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    _completed(stage, 1, 301, 4, 2)
    session = _FakeSession(status=200)
    report = push_results(league.tournament, session, dry_run=False)
    assert report.summary()["pushed"] == 1
    assert session.calls == [
        {"match_number": 301, "goals1": 4, "goals2": 2, "points1": 3, "points2": 0}
    ]


@pytest.mark.django_db
def test_push_live_records_failures():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    _completed(stage, 1, 302, 1, 0)
    session = _FakeSession(status=403)
    report = push_results(league.tournament, session, dry_run=False)
    assert report.summary()["failed"] == 1
    assert "403" in report.failed[0].error


@pytest.mark.django_db
def test_push_live_requires_authenticated_session():
    league = LeagueFactory()
    with pytest.raises(CatigoalError):
        push_results(league.tournament, None, dry_run=False)
