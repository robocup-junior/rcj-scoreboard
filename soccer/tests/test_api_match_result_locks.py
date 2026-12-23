"""Real row-lock ordering between the result API and the referee-app revoke and mint views.
Own module: these tests commit for real (``transaction=True``), so they cannot share the
module world of ``test_api_match_result``."""

import threading

import pytest
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import League
from core.tests.factories import UserFactory
from soccer.api import views as api_views
from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import make_submit, mint_scorer_token
from soccer.views import match_edit
from tests.audit_guard import unlogged_writes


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
    return make_submit(client, match, minted)


def _revoke(token):
    MatchCapabilityToken.objects.filter(pk=token.pk).update(revoked_at=timezone.now())


def _complete(match, reporter, **fields):
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=reporter,
            **fields,
        )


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

    @pytest.mark.sweep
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

    @pytest.mark.sweep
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
            tournament_locked.wait(timeout=1.5)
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
