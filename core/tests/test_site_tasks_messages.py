"""The site tasks about messages (``core.site_tasks.messages``): when each one appears."""

from dataclasses import replace
from datetime import timedelta

import pytest
from django.utils import timezone

from core.models import NotifierStatus, OutboundEmail, SiteSettings
from core.site_tasks import messages
from core.site_tasks.limits import SiteRules
from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.django_db

Status = OutboundEmail.Status


def _rules(*off, **limits):
    kinds = {k.name: k for k in messages.KINDS if k.name not in off}
    for name, limit in limits.items():
        kinds[name] = replace(kinds[name], limit=limit)
    return SiteRules(kinds)


def _keys(now, site_rules=None):
    return [item.key for item in messages.tasks(now, site_rules or _rules())]


@pytest.fixture
def production(settings):
    settings.MAIL_TEST_MODE = False
    settings.PUBLIC_BASE_URL = "https://scores.example.test"


# messages_stopped


def _status(now, scheduler_ago, **fields):
    return NotifierStatus.objects.create(
        pk=1,
        scheduler_pass_at=now - scheduler_ago,
        timed_work_at=now - timedelta(minutes=1),
        **fields,
    )


@pytest.mark.parametrize(
    ("test_mode", "shown"),
    [(True, False), (False, True)],
    ids=["test copy", "production"],
)
def test_a_scheduler_that_never_ran(settings, test_mode, shown):
    settings.MAIL_TEST_MODE = test_mode
    settings.PUBLIC_BASE_URL = "https://scores.example.test"
    assert ("messages_stopped" in _keys(timezone.now())) is shown


@pytest.mark.parametrize("test_mode", [True, False])
@pytest.mark.parametrize(("extra_s", "shown"), [(0, False), (1, True)])
def test_the_scheduler_is_late_after_the_stale_limit(settings, test_mode, extra_s, shown):
    settings.MAIL_TEST_MODE = test_mode
    settings.PUBLIC_BASE_URL = "https://scores.example.test"
    now = timezone.now()
    _status(now, timedelta(seconds=settings.NOTIFIER_STALE_SECONDS + extra_s))
    assert ("messages_stopped" in _keys(now)) is shown


def test_run_now_does_not_hide_a_stopped_scheduler():
    now = timezone.now()
    _status(now, timedelta(hours=1), last_pass_at=now, last_pass_manual=True)
    (item,) = messages.tasks(now, _rules())
    assert item.key == "messages_stopped" and item.persistent and item.level == "danger"


def test_a_failed_planning_pass_stops_messages():
    now = timezone.now()
    _status(now, timedelta(0), last_error="boom", last_error_at=now)
    assert _keys(now) == ["messages_stopped"]


def test_messages_stopped_switched_off():
    assert _keys(timezone.now(), _rules("messages_stopped")) == []


# mail_refused


def _attempt(tournament, status, *, at, attempts=1, claimed=True):
    row = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="a@example.test",
        subject="S",
        status=status,
        attempts=attempts,
        claimed_at=at if claimed else None,
    )
    OutboundEmail.objects.filter(pk=row.pk).update(created_at=at)
    return row


def _refused(now):
    return "mail_refused" in _keys(now, _rules("messages_stopped"))


@pytest.mark.parametrize(("failures", "shown"), [(4, False), (5, True)])
def test_the_newest_attempts_all_failed(production, tournament, failures, shown):
    now = timezone.now()
    _attempt(tournament, Status.SENT, at=now - timedelta(hours=1))
    for i in range(failures):
        status = Status.QUEUED if i % 2 else Status.ERROR  # a retry pending, or given up
        _attempt(tournament, status, at=now - timedelta(minutes=i))
    assert _refused(now) is shown


@pytest.mark.parametrize("sent", [Status.SENT, Status.OPENED, Status.CLICKED])
def test_a_message_sent_since_the_first_failure_clears_it(production, tournament, sent):
    now = timezone.now()
    for i in range(5):
        _attempt(tournament, Status.ERROR, at=now - timedelta(minutes=10 + i))
    _attempt(tournament, sent, at=now - timedelta(minutes=12))
    assert not _refused(now)


def test_mail_sent_inline_counts_by_when_it_was_made(production, tournament):
    now = timezone.now()
    for i in range(5):
        _attempt(tournament, Status.ERROR, at=now - timedelta(minutes=10 + i), claimed=False)
    assert _refused(now)
    _attempt(tournament, Status.SENT, at=now, claimed=False)
    assert not _refused(now)


def test_queued_mail_never_tried_is_no_failure(production, tournament):
    now = timezone.now()
    for i in range(4):
        _attempt(tournament, Status.ERROR, at=now - timedelta(minutes=i))
    _attempt(tournament, Status.QUEUED, at=now, attempts=0, claimed=False)
    assert not _refused(now)


@pytest.mark.parametrize(("limit", "shown"), [(2, True), (3, False)])
def test_the_limit_is_the_sites_rule(production, tournament, limit, shown):
    now = timezone.now()
    _attempt(tournament, Status.ERROR, at=now)
    _attempt(tournament, Status.ERROR, at=now - timedelta(minutes=1))
    site_rules = _rules("messages_stopped", mail_refused=limit)
    assert ("mail_refused" in _keys(now, site_rules)) is shown


def test_mail_refused_silent_in_test_mode_and_when_switched_off(production, settings, tournament):
    now = timezone.now()
    for i in range(5):
        _attempt(tournament, Status.ERROR, at=now - timedelta(minutes=i))
    assert "mail_refused" not in _keys(now, _rules("messages_stopped", "mail_refused"))
    settings.MAIL_TEST_MODE = True
    assert not _refused(now)


# sending_off


@pytest.fixture
def waiting(tournament):
    return _attempt(tournament, Status.QUEUED, at=timezone.now(), attempts=0, claimed=False)


def _running(**fields):
    today = timezone.now().date()
    return TournamentFactory(
        goes_live_on=today, start_date=today, end_date=today + timedelta(days=1), **fields
    )


def _sending_off(site_rules=None):
    return "sending_off" in _keys(timezone.now(), site_rules or _rules("messages_stopped"))


@pytest.mark.sending_switch
@pytest.mark.parametrize(
    ("sending_on", "running", "shown"),
    [
        (False, {}, True),
        (True, {}, False),
        (False, None, False),
        (False, {"is_archived": True}, False),
    ],
    ids=["off while running", "on", "no tournament runs", "archived"],
)
def test_sending_off_while_a_tournament_runs(production, waiting, sending_on, running, shown):
    SiteSettings.objects.create(mail_sending_enabled=sending_on)
    if running is not None:
        _running(**running)
    assert _sending_off() is shown


@pytest.mark.sending_switch
def test_sending_off_needs_waiting_messages(production):
    _running()
    assert not _sending_off()


@pytest.mark.sending_switch
def test_sending_off_silent_in_test_mode_and_when_switched_off(production, settings, waiting):
    _running()
    assert not _sending_off(_rules("messages_stopped", "sending_off"))
    settings.MAIL_TEST_MODE = True
    assert not _sending_off()
