"""Tests for the match reopen service + HTML views (#29)."""

import logging

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.models import PendingToast
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.services.match_reopen import ReopenOutcome, reopen_match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _completed_match(tournament=None, reporter=None):
    """Seed a COMPLETED match with a reporter, using .save() so version
    starts at a known value."""
    tournament = tournament or TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(stage=stage, home_team=home, away_team=away, status=Match.Status.SCHEDULED)
    match.status = Match.Status.COMPLETED
    match.home_goals = 3
    match.away_goals = 1
    match.home_points, match.away_points = Match.auto_points_for(3, 1, tournament)
    match.reported_by = reporter or UserFactory()
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    return tournament, match


class TestReopenServiceHappyPath:
    def test_completed_match_becomes_scheduled(self):
        _, match = _completed_match()
        host = UserFactory()
        pre_version = match.version

        outcome = reopen_match(match=match, actor=host, submitted_version=pre_version)

        assert isinstance(outcome, ReopenOutcome)
        assert outcome.ok is True
        assert outcome.reason is None
        assert outcome.match.status == Match.Status.SCHEDULED
        assert outcome.match.home_goals is None
        assert outcome.match.away_goals is None
        assert outcome.match.home_points is None
        assert outcome.match.away_points is None
        assert outcome.match.reported_by is None
        assert outcome.match.reported_at is None
        assert outcome.match.comment == ""
        assert outcome.match.version == pre_version + 1

    def test_forfeited_match_becomes_scheduled(self):
        # Build a fresh scheduled match and transition scheduled→forfeited
        # (the completed→forfeited transition is blocked by the state
        # machine, so we do not piggyback off _completed_match).
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        home = TeamFactory(league=league)
        away = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=home,
            away_team=away,
            status=Match.Status.SCHEDULED,
        )
        match.status = Match.Status.FORFEITED
        match.home_points = 0
        match.away_points = tournament.points_win
        match.reported_by = UserFactory()
        match.reported_at = timezone.now()
        match.save()
        match.refresh_from_db()

        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.ok is True
        assert outcome.match.status == Match.Status.SCHEDULED


class TestReopenServiceRejections:
    @pytest.mark.parametrize(
        "status",
        [
            Match.Status.SCHEDULED,
            Match.Status.CANCELLED,
            Match.Status.WITHDRAWN_FORFEIT,
        ],
    )
    def test_non_reopenable_status(self, status):
        _, match = _completed_match()
        # Bypass state-machine validation via QuerySet.update so we can
        # seed arbitrary terminal/scheduled statuses for the test.
        Match.objects.filter(pk=match.pk).update(status=status)
        match.refresh_from_db()
        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.ok is False
        assert outcome.reason == "terminal_mismatch"

    def test_stale_version_fails_with_conflict(self):
        _, match = _completed_match()
        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version + 99)
        assert outcome.ok is False
        assert outcome.reason == "version_mismatch"


class TestReopenServiceToast:
    def test_toast_queued_for_original_reporter(self):
        reporter = UserFactory()
        _, match = _completed_match(reporter=reporter)
        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.toast_queued is True
        toasts = list(PendingToast.objects.filter(recipient=reporter))
        assert len(toasts) == 1
        toast = toasts[0]
        assert toast.level == "warning"
        assert match.code in toast.text
        assert host.email in toast.text
        assert "re-submission" in toast.text.lower()

    def test_no_toast_when_host_is_reporter(self):
        host = UserFactory()
        _, match = _completed_match(reporter=host)
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.toast_queued is False
        assert PendingToast.objects.count() == 0

    def test_null_reported_by_logs_warning_and_skips_toast(self, caplog):
        _, match = _completed_match()
        # QuerySet.update bypasses the completed-needs-reported_by
        # invariant; simulates the defensive "impossible but possible"
        # branch the service must handle cleanly.
        Match.objects.filter(pk=match.pk).update(reported_by=None, reported_at=None)
        match.refresh_from_db()
        host = UserFactory()
        with caplog.at_level(logging.WARNING, logger="soccer.services.match_reopen"):
            outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.ok is True
        assert outcome.toast_queued is False
        assert PendingToast.objects.count() == 0
        assert any("reported_by" in rec.getMessage() for rec in caplog.records)


class TestReopenServiceAuditLog:
    def test_reopen_emits_distinct_auditlog_entry(self):
        _, match = _completed_match()
        host = UserFactory()
        pre_version = match.version
        pre_count = LogEntry.objects.filter(actor=host).count()
        reopen_match(match=match, actor=host, submitted_version=pre_version)
        entries = LogEntry.objects.filter(actor=host)
        assert entries.count() == pre_count + 1
        entry = entries.order_by("-timestamp").first()
        changes = entry.changes_dict
        assert changes.get("__action__") == ["", "reopen"]
        assert "status" in changes
        assert changes["status"][1] == Match.Status.SCHEDULED
        assert changes["version"][1] == str(pre_version + 1)
