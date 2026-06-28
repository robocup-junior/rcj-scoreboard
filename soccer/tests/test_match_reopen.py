"""Tests for the match reopen service + HTML views (#29)."""

import logging
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import PendingToast
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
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
        assert match.status == Match.Status.SCHEDULED
        assert match.home_goals is None
        assert match.away_goals is None
        assert match.home_points is None
        assert match.away_points is None
        assert match.reported_by is None
        assert match.reported_at is None
        assert match.comment == ""
        assert match.version == pre_version + 1

    def test_reopen_clears_referee_confirmations(self):
        # A reopened match wipes the previous result, including the referee
        # app's per-team confirmation flags — otherwise a re-completed match
        # would carry stale agreement from a result the teams never saw.
        _, match = _completed_match()
        Match.objects.filter(pk=match.pk).update(home_confirmed=True, away_confirmed=True)
        match.refresh_from_db()
        host = UserFactory()

        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)

        assert outcome.ok is True
        assert match.home_confirmed is False
        assert match.away_confirmed is False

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
        assert match.status == Match.Status.SCHEDULED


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

    def test_nested_atomic_caller_is_refused(self):
        """The service uses ``atomic(durable=True)`` so a caller that
        wraps us in its own ``transaction.atomic()`` is rejected with
        ``RuntimeError`` — otherwise our block becomes a savepoint and
        the docstring's "outer commit then propagate" contract breaks.
        """
        _, match = _completed_match()
        host = UserFactory()
        with pytest.raises(RuntimeError), transaction.atomic():
            reopen_match(match=match, actor=host, submitted_version=match.version)
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED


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
        # Reopen is tagged in additional_data so audit consumers can
        # distinguish it from a normal amend without polluting the
        # field-diff namespace.
        assert entry.additional_data == {"event": "match_reopen"}
        changes = entry.changes_dict
        # Only real model fields appear in the diff — no synthetic keys.
        assert "__action__" not in changes
        assert changes["status"][1] == Match.Status.SCHEDULED
        assert changes["version"][1] == str(pre_version + 1)


def _host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    return user


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


class TestReopenConfirmGet:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_host_sees_confirm_page(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.get(self._url(tournament, match))
        assert response.status_code == 200
        assert b'name="version"' in response.content
        assert f'value="{match.version}"'.encode() in response.content
        assert b"Reopen match" in response.content

    def test_editor_gets_403(self, client):
        tournament, match = _completed_match()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.get(self._url(tournament, match))
        assert response.status_code == 403

    def test_anonymous_redirects_to_login(self, client):
        tournament, match = _completed_match()
        response = client.get(self._url(tournament, match))
        assert response.status_code in (301, 302)
        assert "/accounts/login" in response["Location"]

    def test_notify_line_shows_when_reporter_is_not_host(self, client):
        reporter = UserFactory(email="alice@example.test")
        tournament, match = _completed_match(reporter=reporter)
        host = _host(tournament)
        client.force_login(host)
        response = client.get(self._url(tournament, match))
        assert b"alice@example.test" in response.content
        assert b"will be notified" in response.content

    def test_notify_line_omitted_on_host_self_reopen(self, client):
        tournament = TournamentFactory(is_public=True)
        host = _host(tournament)
        _, match = _completed_match(tournament=tournament, reporter=host)
        client.force_login(host)
        response = client.get(self._url(tournament, match))
        assert response.status_code == 200
        assert b"will be notified" not in response.content

    def test_scheduled_match_redirects_with_warning(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        host = _host(tournament)
        client.force_login(host)
        response = client.get(self._url(tournament, match), follow=False)
        assert response.status_code == 302


class TestReopenPost:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_reopen",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_host_post_succeeds_and_redirects(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    def test_region_admin_post_succeeds(self, client):
        from core.tests.factories import RegionAdminFactory

        tournament, match = _completed_match()
        admin = UserFactory()
        RegionAdminFactory(user=admin, region=tournament.region)
        client.force_login(admin)
        response = client.post(
            self._url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    def test_editor_post_returns_403(self, client):
        tournament, match = _completed_match()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.post(
            self._url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 403
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_anonymous_post_redirects_to_login(self, client):
        tournament, match = _completed_match()
        response = client.post(
            self._url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code in (301, 302)

    def test_stale_version_renders_409(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._url(tournament, match),
            {"version": match.version + 99},
        )
        assert response.status_code == 409
        assert b"updated by someone else" in response.content
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_missing_version_renders_409(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(self._url(tournament, match), {})
        assert response.status_code == 409

    def test_huge_version_renders_409_not_500(self, client):
        # Values above int4 (2**31 - 1) would raise at the DB layer on
        # PostgreSQL; the view must treat out-of-range as a conflict,
        # same as garbage input.
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._url(tournament, match),
            {"version": 10**20},
        )
        assert response.status_code == 409
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_non_reopenable_status_redirects_with_warning(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 302


class TestReopenButtonOnEditPage:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_host_sees_reopen_button_on_completed(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.get(self._url(tournament, match))
        assert response.status_code == 200
        assert b"Reopen match" in response.content
        expected_href = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert expected_href.encode() in response.content

    def test_editor_does_not_see_reopen_button(self, client):
        tournament, match = _completed_match()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.get(self._url(tournament, match))
        assert response.status_code == 200
        assert b"Reopen match" not in response.content

    def test_cancelled_match_hides_reopen_button(self, client):
        tournament, match = _completed_match()
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        host = _host(tournament)
        client.force_login(host)
        response = client.get(self._url(tournament, match))
        assert response.status_code == 200
        assert b"Reopen match" not in response.content


class TestReopenUnderAtomicRequests:
    def test_reopen_succeeds_with_atomic_requests_enabled(self, client, settings):
        """ATOMIC_REQUESTS wraps the view's dispatch in an outer atomic.
        The reopen service uses ``atomic(durable=True)``, which would
        collide with the outer request-level atomic and 500 every
        reopen POST. The view is decorated with
        ``transaction.non_atomic_requests`` to opt out at dispatch —
        pin that so a deployment can flip ATOMIC_REQUESTS safely."""
        settings.DATABASES["default"]["ATOMIC_REQUESTS"] = True
        try:
            tournament, match = _completed_match()
            host = _host(tournament)
            client.force_login(host)
            response = client.post(
                reverse(
                    "soccer:match_reopen",
                    kwargs={"slug": tournament.slug, "code": match.code},
                ),
                {"version": match.version},
            )
            assert response.status_code == 302
            match.refresh_from_db()
            assert match.status == Match.Status.SCHEDULED
        finally:
            settings.DATABASES["default"]["ATOMIC_REQUESTS"] = False


class TestReopenToastEndToEnd:
    """Toast delivery through the real request/response cycle — exercises
    the context processor + template render path that unit tests cannot."""

    def test_editor_sees_toast_on_next_page_load(self, client):
        reporter = UserFactory(email="alice@example.test")
        tournament, match = _completed_match(reporter=reporter)
        TournamentMembershipFactory(user=reporter, tournament=tournament, role="editor")
        host = _host(tournament)

        client.force_login(host)
        client.post(
            reverse(
                "soccer:match_reopen",
                kwargs={"slug": tournament.slug, "code": match.code},
            ),
            {"version": match.version},
        )
        client.logout()

        # Alice (the editor/reporter) hits the results-entry grid.
        # Two things must be true simultaneously: she sees the toast
        # (delivered via base.html's messages block, drained by the
        # pending_toasts context processor), AND the reopened match
        # appears as a row in the grid ready for re-entry. The row is
        # identified by its ``data-submit-url`` attribute, which only
        # renders for grid rows — not for toast text that happens to
        # mention the match code.
        client.force_login(reporter)
        response = client.get(
            reverse("soccer:results_entry", kwargs={"slug": tournament.slug}),
            # ``date=all`` disables the grid's default today-filter so
            # the assertion doesn't depend on when the fixture's match
            # was scheduled relative to test-run time. In production
            # the editor can flip the same filter.
            {"date": "all"},
        )
        assert response.status_code == 200
        assert b"was reopened by" in response.content
        submit_url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert f'data-submit-url="{submit_url}"'.encode() in response.content

    def test_toast_only_appears_once(self, client):
        reporter = UserFactory()
        tournament, match = _completed_match(reporter=reporter)
        TournamentMembershipFactory(user=reporter, tournament=tournament, role="editor")
        host = _host(tournament)

        client.force_login(host)
        client.post(
            reverse(
                "soccer:match_reopen",
                kwargs={"slug": tournament.slug, "code": match.code},
            ),
            {"version": match.version},
        )
        client.logout()

        client.force_login(reporter)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        first = client.get(url)
        second = client.get(url)
        assert b"was reopened by" in first.content
        assert b"was reopened by" not in second.content


class TestReopenDownstreamPropagation:
    def test_stale_feeder_skips_propagation(self, caplog):
        """If a concurrent write advances the feeder past the version the
        reopen just committed, the propagation helper must SKIP rather
        than clear dependents based on the stale in-memory snapshot.
        Otherwise the newer writer's propagation would be silently
        undone."""
        _, match = _completed_match()
        host = UserFactory()
        pre_version = match.version

        from soccer.services.match_writes import (
            resolve_downstream_placeholders_best_effort,
        )

        # Simulate a concurrent writer advancing the row by one version
        # after our hypothetical reopen-CAS but before our propagation
        # would run. The helper must detect the drift and skip cleanly.
        Match.objects.filter(pk=match.pk).update(version=pre_version + 2)

        with caplog.at_level(logging.INFO, logger="soccer.services.match_writes"):
            ok = resolve_downstream_placeholders_best_effort(
                match, actor=host, expected_feeder_version=pre_version + 1
            )
        assert ok is True  # skip is not a failure
        assert any("skipping propagation" in rec.getMessage() for rec in caplog.records)

    def test_propagation_failure_does_not_fail_reopen(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_reopen",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        with patch(
            "soccer.services.match_writes.resolve_downstream_placeholders",
            side_effect=RuntimeError("boom"),
        ):
            response = client.post(url, {"version": match.version})
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED
        follow = client.get(response["Location"])
        body = follow.content.lower()
        assert b"propagation failed" in body or b"dependent matches" in body
