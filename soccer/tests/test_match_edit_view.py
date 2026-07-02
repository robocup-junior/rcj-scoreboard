"""Integration tests for the match-result edit view (#27)."""

from unittest.mock import patch
from urllib.parse import quote

import pytest
from django.urls import reverse
from django.utils.timezone import now as timezone_now

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _match_for_tournament():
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
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


# Characters that Django's URL reversal keeps unencoded (RFC 3986
# sub-delimiters plus a few generic-delimiter / unreserved chars).
# ``#`` is intentionally absent: it is a fragment delimiter and Django
# always percent-encodes it in path segments.
_URL_SAFE = "!$&'()*+,;=/~:@"


class TestMatchEditURL:
    def test_url_reverses(self):
        tournament, match = _match_for_tournament()
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        expected = f"/t/{tournament.slug}/matches/{quote(match.code, safe=_URL_SAFE)}/edit/"
        assert url == expected


class TestMatchEditGet:
    def test_editor_sees_form_with_hidden_version(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b'name="version"' in response.content
        assert b'type="hidden"' in response.content
        # Status select reflects the allowed transitions from scheduled.
        assert b'value="completed"' in response.content
        assert b'value="forfeited"' in response.content
        assert b'value="cancelled"' in response.content
        # withdrawn_forfeit must NOT appear as an option.
        assert b'value="withdrawn_forfeit"' not in response.content

    def test_terminal_status_renders_readonly(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        # Force the match into a terminal state via direct update
        # (model save() would reject the transition without the proper
        # chain). The CheckConstraint still allows 'cancelled' as a
        # status value.
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b"terminal" in response.content.lower()
        # No form — terminal template has no submit button for the form.
        assert b'name="version"' not in response.content

    def test_completed_match_shows_per_team_confirmation_state(self, client):
        # A completed result carries per-team sign-off from the referee
        # app. The edit page surfaces it so a host can see, per side,
        # whether the team agreed with the submitted result.
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=3,
            away_goals=1,
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
            home_confirmed=True,
            away_confirmed=False,
        )
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        content = response.content
        # Both sides expose a confirmation indicator...
        assert b'data-confirmation="home"' in content
        assert b'data-confirmation="away"' in content
        # ...reflecting their independent state. A completed result is
        # final (the referee-app token is consumed at submission), so the
        # unconfirmed side reads "Not confirmed", not a pending state.
        assert b"Team confirmed" in content
        assert b"Not confirmed" in content

    def test_scheduled_match_hides_confirmation_state(self, client):
        # A scheduled match has no submitted result, so there is nothing
        # for the teams to confirm — the indicator must not render.
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b'data-confirmation="home"' not in response.content
        assert b'data-confirmation="away"' not in response.content


class TestMatchEditPermissions:
    def test_anonymous_redirects_to_login_on_public_tournament(self, client):
        tournament, match = _match_for_tournament()  # public=True
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        # Visibility check passes (public tournament) but the role
        # check kicks in; anonymous users hit the login redirect.
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_anonymous_404_on_private_tournament(self, client):
        tournament = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
        )
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        # Private slug must 404 (no login redirect) so slug existence
        # does not leak.
        assert response.status_code == 404

    def test_non_member_of_private_tournament_404(self, client):
        tournament = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
        )
        outsider = UserFactory()
        client.force_login(outsider)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 404

    def test_host_of_tournament_is_also_allowed(self, client):
        tournament, match = _match_for_tournament()
        host = UserFactory()
        TournamentMembershipFactory(user=host, tournament=tournament, role="host")
        client.force_login(host)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200

    def test_editor_on_tournament_a_cannot_view_match_on_tournament_b(self, client):
        """Pin the object-scoping guarantee in get_match(): even though
        the editor's URL contains tournament B's slug, the view filters
        matches by `stage__league__tournament=self.tournament`, so a
        match on A loaded via B's URL must 404 — not silently render
        with A's data.

        This is the single load-bearing line that prevents an editor
        with access to tournament B from seeing (or editing) matches
        on tournament A by URL-tampering.
        """
        tournament_a = TournamentFactory(is_public=True, slug="alpha")
        tournament_b = TournamentFactory(is_public=True, slug="bravo")
        league_a = LeagueFactory(tournament=tournament_a)
        stage_a = StageFactory(league=league_a)
        match_on_a = MatchFactory(
            stage=stage_a,
            home_team=TeamFactory(league=league_a),
            away_team=TeamFactory(league=league_a),
        )
        editor_on_b = UserFactory()
        TournamentMembershipFactory(user=editor_on_b, tournament=tournament_b, role="editor")
        client.force_login(editor_on_b)
        # Construct the URL with B's slug but A's match code.
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament_b.slug, "code": match_on_a.code},
        )
        response = client.get(url)
        assert response.status_code == 404


class TestMatchEditPostHappy:
    def _post(self, client, tournament, match, **post):
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        data = {
            "version": post.pop("version", match.version),
            "status": post.pop("status", "completed"),
            "home_goals": post.pop("home_goals", "2"),
            "away_goals": post.pop("away_goals", "1"),
            "forfeit_side": post.pop("forfeit_side", ""),
            "comment": post.pop("comment", ""),
        }
        data.update(post)
        return client.post(url, data)

    def test_completed_submit_persists_result_and_bumps_version(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        before_version = match.version
        response = self._post(client, tournament, match, home_goals=3, away_goals=1)
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_goals == 3
        assert match.away_goals == 1
        # Points auto-computed: home wins → (points_win, points_loss).
        assert match.home_points == tournament.points_win
        assert match.away_points == tournament.points_loss
        assert match.reported_by == editor
        assert match.reported_at is not None
        assert match.version == before_version + 1

    def test_completed_amend_clears_referee_confirmations(self, client):
        # A host amending a referee-confirmed result enters a new result by
        # hand; the teams never confirmed it, so both confirmation flags must
        # be cleared (the edit form does not collect them).
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
            home_confirmed=True,
            away_confirmed=True,
        )
        match.refresh_from_db()

        response = self._post(
            client, tournament, match, home_goals=3, away_goals=1, version=match.version
        )

        assert response.status_code == 302
        match.refresh_from_db()
        assert match.home_goals == 3
        assert match.home_confirmed is False
        assert match.away_confirmed is False

    def test_cancel_clears_result_fields(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = self._post(
            client,
            tournament,
            match,
            status="cancelled",
            home_goals="",
            away_goals="",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.CANCELLED
        assert match.home_goals is None
        assert match.away_goals is None
        assert match.home_points is None
        assert match.away_points is None

    def test_forfeit_home_sets_correct_points(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = self._post(
            client,
            tournament,
            match,
            status="forfeited",
            forfeit_side="home",
            home_goals="0",
            away_goals="0",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.FORFEITED
        # Home forfeits → home loses → home 0 : away points_win
        assert match.home_points == 0
        assert match.away_points == tournament.points_win

    def test_forfeit_away_sets_correct_points(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = self._post(
            client,
            tournament,
            match,
            status="forfeited",
            forfeit_side="away",
            home_goals="0",
            away_goals="0",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.home_points == tournament.points_win
        assert match.away_points == 0

    def test_completed_submit_advances_updated_at(self, client):
        """CAS bypasses auto_now; _build_payload must include updated_at
        explicitly so operational tooling + the 409 conflict banner
        fallback see fresh timestamps.
        """
        from datetime import timedelta

        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        before = match.updated_at
        self._post(client, tournament, match)
        match.refresh_from_db()
        assert match.updated_at > before
        # Sanity: should be within a few seconds of now (not the
        # creation timestamp).
        assert timezone_now() - match.updated_at < timedelta(seconds=5)

    def test_completed_submit_records_auditlog_entry(self, client):
        """CAS bypasses save() and thus auditlog's pre_save signal.
        The view must emit an explicit LogEntry so conflict banners
        and audit pages show the real editor, not a stale CREATE entry.
        """
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        ct = ContentType.objects.get_for_model(Match)
        before_count = LogEntry.objects.filter(
            content_type=ct,
            object_pk=str(match.pk),
        ).count()
        self._post(client, tournament, match)
        entries = LogEntry.objects.filter(
            content_type=ct,
            object_pk=str(match.pk),
        ).order_by("-timestamp")
        assert entries.count() == before_count + 1
        latest = entries.first()
        assert latest.action == LogEntry.Action.UPDATE
        assert latest.actor == editor
        # The diff should include version and updated_at (fields that
        # every CAS write materially changes) as well as semantic
        # changes (status, goals, etc.). Previously these were omitted,
        # requiring force_log=True to paper over empty diffs.
        changes = latest.changes_dict
        assert "version" in changes
        assert "updated_at" in changes
        assert "status" in changes  # scheduled → completed

    def test_placeholder_resolver_failure_does_not_rollback_feeder(self, client):
        """CRITICAL: if resolve_downstream_placeholders raises a
        FixtureGenerationError, the feeder match's result must remain
        committed. The resolver runs in its own transaction.atomic()
        (separate from the feeder CAS) so a resolver rollback cannot
        reach the already-committed feeder row.
        """
        from soccer.fixtures import FixtureGenerationError

        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        before_version = match.version

        with patch(
            "soccer.services.match_writes.resolve_downstream_placeholders",
            side_effect=FixtureGenerationError("downstream corruption"),
        ):
            response = self._post(client, tournament, match, home_goals=3, away_goals=1)

        # Feeder result persisted despite resolver failure.
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_goals == 3
        assert match.version == before_version + 1

    def test_placeholder_resolver_validationerror_does_not_500(self, client):
        """HIGH correctness: resolver can raise ValidationError when
        dep.save() hits a model FK invariant. Must flash + redirect,
        not 500.
        """
        from django.core.exceptions import ValidationError

        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        with patch(
            "soccer.services.match_writes.resolve_downstream_placeholders",
            side_effect=ValidationError("home_team and away_team must differ"),
        ):
            response = self._post(client, tournament, match, home_goals=3, away_goals=1)
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_goals == 3

    def test_completed_submit_propagates_to_placeholder(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)

        # Create a downstream match that references this match's code
        # via home_placeholder.
        MatchFactory(
            stage=match.stage,
            home_team=None,
            away_team=TeamFactory(league=match.stage.league),
            home_placeholder=f"Winner of {match.code}",
            status=Match.Status.SCHEDULED,
        )

        with patch("soccer.services.match_writes.resolve_downstream_placeholders") as mock_resolve:
            self._post(client, tournament, match, home_goals=4, away_goals=1)

        assert mock_resolve.called
        called_match = mock_resolve.call_args[0][0]
        assert called_match.pk == match.pk

    def test_completed_submit_propagates_to_real_downstream_match(self, client):
        """End-to-end: a real single-elim bracket where completing a
        feeder populates the downstream match's home_team via
        resolve_downstream_placeholders — no mocks. Previously this
        test mocked the resolver and never exercised the transaction
        contract; a Round 1 refactor moved the resolver outside
        atomic() and silently broke all real propagation. This test
        exists so regressions of that kind cannot hide behind mocks.
        """
        from core.tests.factories import StageEntryFactory
        from soccer.fixtures import generate_single_elim
        from soccer.models import STAGE_TYPE_SINGLE_ELIM
        from soccer.tests.factories import SoccerStageConfigFactory

        tournament = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        # Four seeded entries so the bracket is fully populated.
        for seed in range(1, 5):
            StageEntryFactory(stage=stage, seed=seed)

        matches = generate_single_elim(stage)
        by_label = {m.code.rsplit(":", 1)[-1]: m for m in matches}
        sf1 = by_label["SF1"]
        final = by_label["F"]

        # Sanity: final has no teams yet — placeholders not resolved.
        assert final.home_team is None

        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(
            reverse(
                "soccer:match_edit",
                kwargs={"slug": tournament.slug, "code": sf1.code},
            ),
            {
                "version": sf1.version,
                "status": "completed",
                "home_goals": "3",
                "away_goals": "1",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 302

        final.refresh_from_db()
        sf1.refresh_from_db()
        # Propagation actually happened: SF1 home won (3:1),
        # so final.home_team must be SF1's home team.
        assert final.home_team_id == sf1.home_team_id


class TestMatchEditPostValidation:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_completed_without_goals_renders_field_errors(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version,
                "status": "completed",
                "home_goals": "",
                "away_goals": "",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 200  # re-render
        assert b"Required for this status." in response.content
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED  # unchanged
        assert match.version == 0

    def test_illegal_transition_from_completed_is_blocked(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        # Push the match to completed via save() (legal transition).
        match.home_goals = 2
        match.away_goals = 1
        match.status = Match.Status.COMPLETED
        match.reported_by = editor
        match.reported_at = timezone_now()
        match.save()
        match.refresh_from_db()
        client.force_login(editor)
        # Try to move it back to scheduled — form only offers
        # 'completed' in the status choices, so a forged POST sends
        # status=scheduled. The form's ChoiceField rejects unknown
        # choices → field error, no DB change.
        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version,
                "status": "scheduled",
                "home_goals": "2",
                "away_goals": "1",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 200
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_single_elim_tie_is_rejected_by_model_invariant(self, client):
        from core.tests.factories import LeagueFactory, StageFactory, TeamFactory

        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        # Single-elim stage forbids tied completed scores.
        stage = StageFactory(league=league, stage_type="single_elim")
        home = TeamFactory(league=league)
        away = TeamFactory(league=league)
        match = MatchFactory(stage=stage, home_team=home, away_team=away)
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version,
                "status": "completed",
                "home_goals": "3",
                "away_goals": "3",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 200
        assert b"winner" in response.content.lower()
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    def test_unknown_model_error_field_maps_to_non_field_error(self, client, monkeypatch):
        """If Match._validation_errors() returns an error keyed on a
        field not exposed by MatchResultForm (e.g. ``code``), the view
        must fall back to the form's non-field-errors bucket rather
        than raising ValueError on add_error.
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)

        # Force _validation_errors to return a dict keyed on a field
        # the form doesn't expose.
        def fake_errors(self):
            return {"code": ["duplicate code would violate uniqueness"]}

        monkeypatch.setattr(Match, "_validation_errors", fake_errors)

        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version,
                "status": "completed",
                "home_goals": "2",
                "away_goals": "1",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 200
        assert b"duplicate code would violate uniqueness" in response.content
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED


class TestMatchEditConflict:
    def _url(self, tournament, match):
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_stale_submit_renders_409_with_both_values(self, client):
        tournament, match = _match_for_tournament()
        editor_a = UserFactory(email="alice@example.test")
        editor_b = UserFactory(email="bob@example.test")
        TournamentMembershipFactory(user=editor_a, tournament=tournament, role="editor")
        TournamentMembershipFactory(user=editor_b, tournament=tournament, role="editor")
        starting_version = match.version

        # A commits first (v0 → v1).
        client.force_login(editor_a)
        client.post(
            self._url(tournament, match),
            {
                "version": starting_version,
                "status": "completed",
                "home_goals": "5",
                "away_goals": "2",
                "forfeit_side": "",
                "comment": "",
            },
        )
        match.refresh_from_db()
        assert match.home_goals == 5
        assert match.version == starting_version + 1

        # B still holds v0 locally, submits — must 409.
        client.force_login(editor_b)
        response = client.post(
            self._url(tournament, match),
            {
                "version": starting_version,
                "status": "completed",
                "home_goals": "6",
                "away_goals": "3",
                "forfeit_side": "",
                "comment": "B thinks 6:3",
            },
        )
        assert response.status_code == 409
        content = response.content.decode()
        # Banner mentions Alice.
        assert "alice@example.test" in content
        # Current column shows Alice's numbers.
        assert "5" in content and "2" in content
        # User's submission preserved in form inputs (Bob's numbers).
        assert "6" in content and "3" in content
        # Hidden version now carries v1 so a resubmit lines up.
        assert f'value="{starting_version + 1}"' in content

    def test_let_me_decide_normal_submit_succeeds(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Manually bump version to simulate another write happening.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1,
            home_goals=4,
            away_goals=1,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
        )
        current_version = match.version + 1

        # Editor submits "manual" with the new version and merged values.
        response = client.post(
            self._url(tournament, match),
            {
                "version": current_version,
                "status": "completed",
                "home_goals": "7",
                "away_goals": "2",
                "forfeit_side": "",
                "comment": "merged",
                "resolution": "manual",
            },
        )
        assert response.status_code == 302  # success
        match.refresh_from_db()
        assert match.home_goals == 7
        assert match.version == current_version + 1

    def test_409_banner_does_not_name_current_user_when_auditlog_empty(self, client):
        """If auditlog is empty and match.reported_by == current user,
        the banner must fall through to "another editor" — not
        contradict itself by naming the viewer as the other editor.
        """
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        # Simulate: another actor wrote, advanced version, and
        # happened to set reported_by to this same editor (e.g.
        # a host's CAS on their behalf). Use .update() to bypass
        # auditlog signals, then delete any existing auditlog entries
        # (the factory emits a "Created" entry) to exercise the
        # empty-auditlog fallback ladder.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1,
            home_goals=1,
            away_goals=0,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
        )
        ct = ContentType.objects.get_for_model(Match)
        LogEntry.objects.filter(content_type=ct, object_pk=str(match.pk)).delete()

        client.force_login(editor)
        response = client.post(
            self._url(tournament, match),
            {
                # Stale version → 409.
                "version": match.version,
                "status": "completed",
                "home_goals": "2",
                "away_goals": "2",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 409
        content = response.content.decode()
        # The banner and "Current (from …)" column must use the generic
        # fallback — NOT the current user's email.  Note: the base
        # template renders request.user.email in the nav avatar, so we
        # check the specific banner phrases rather than the full page.
        assert "updated by <strong>another editor</strong>" in content
        assert "Current (from another editor)" in content
        assert "updated by <strong>" + editor.email not in content

    def test_keep_mine_retries_successfully(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Simulate someone else having bumped the version.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1,
            home_goals=4,
            away_goals=1,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
        )
        current_version = match.version + 1

        # Editor clicks "Keep mine" — visible form IS the source of truth.
        response = client.post(
            self._url(tournament, match),
            {
                "version": current_version,
                "status": "completed",
                "home_goals": "9",
                "away_goals": "0",
                "forfeit_side": "",
                "comment": "my call",
                "resolution": "keep_mine",
            },
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.home_goals == 9
        assert match.away_goals == 0
        assert match.comment == "my call"

    def test_use_theirs_writes_nothing(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Snapshot the current state.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1,
            home_goals=4,
            away_goals=1,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
        )
        match.refresh_from_db()
        version_before = match.version

        response = client.post(
            self._url(tournament, match),
            {
                "version": version_before,
                "status": "completed",
                "home_goals": "9",
                "away_goals": "0",
                "forfeit_side": "",
                "comment": "",
                "resolution": "use_theirs",
            },
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.version == version_before  # no write
        assert match.home_goals == 4  # unchanged

    def test_keep_mine_runs_shadow_validation_single_elim_tie(self, client):
        """keep_mine must not bypass Task 6's shadow-instance model
        validation. A 3-3 tie on a single-elim match via keep_mine
        must be rejected as a form error — not silently persisted.
        """
        from core.tests.factories import LeagueFactory, StageFactory, TeamFactory

        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type="single_elim")
        home = TeamFactory(league=league)
        away = TeamFactory(league=league)
        match = MatchFactory(stage=stage, home_team=home, away_team=away)
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        # Simulate another editor having written first.
        Match.objects.filter(pk=match.pk).update(
            version=match.version + 1,
            home_goals=1,
            away_goals=0,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
        )
        current_version = match.version + 1
        response = client.post(
            self._url(tournament, match),
            {
                "version": current_version,
                "status": "completed",
                "home_goals": "3",
                "away_goals": "3",  # tie — invalid for single_elim
                "forfeit_side": "",
                "comment": "",
                "resolution": "keep_mine",
            },
        )
        assert response.status_code == 200  # re-render, not persisted
        assert b"winner" in response.content.lower()
        match.refresh_from_db()
        # Match still has the other editor's 1-0 values.
        assert match.home_goals == 1
        assert match.away_goals == 0

    def test_stale_submit_to_now_cancelled_match_renders_conflict(self, client):
        """CRITICAL: if match was raced to cancelled after user loaded
        the form, a stale POST must render the 409 conflict page — not
        404 and silently lose the user's typed submission.
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        starting_version = match.version
        # Simulate another editor setting cancelled + bumping version.
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.CANCELLED,
            version=starting_version + 1,
        )
        # Stale submit — carries the pre-race version.
        response = client.post(
            self._url(tournament, match),
            {
                "version": starting_version,
                "status": "completed",
                "home_goals": "4",
                "away_goals": "1",
                "forfeit_side": "",
                "comment": "I wanted to complete this!",
            },
        )
        assert response.status_code == 409
        content = response.content.decode()
        # User's typed values are preserved in the page.
        assert "4" in content and "1" in content
        assert "I wanted to complete this!" in content
        # The banner mentions the current state.
        assert b"Cancelled" in response.content or b"cancelled" in response.content

    def test_unknown_resolution_treated_as_manual(self, client, caplog):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version,
                "status": "completed",
                "home_goals": "1",
                "away_goals": "0",
                "forfeit_side": "",
                "comment": "",
                "resolution": "definitely-not-a-real-value",
            },
        )
        assert response.status_code == 302  # normal path
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        # Check the warning was logged.
        assert any("Unknown resolution value" in record.message for record in caplog.records)

    def test_terminal_conflict_manual_resubmit_redirects_with_warning(self, client):
        """After a 409 on a now-terminal match, clicking the main
        'Save merged values' button (resolution=manual) must not 404.
        Instead flash a reopen-required message and redirect so the
        user is not stuck.
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.CANCELLED,
            version=match.version + 1,
        )
        current_version = match.version + 1
        # Resubmit with current version — simulates clicking "Save
        # merged values" on the 409 page.
        response = client.post(
            self._url(tournament, match),
            {
                "version": current_version,
                "status": "completed",
                "home_goals": "3",
                "away_goals": "1",
                "forfeit_side": "",
                "comment": "",
            },
        )
        assert response.status_code == 302
        assert response["Location"] == reverse(
            "tournament:dashboard",
            kwargs={"slug": tournament.slug},
        )

    def test_stale_submit_with_illegal_status_renders_409_not_form_error(self, client):
        """Stale POST whose status is not in current match's allowed
        transitions must render 409 conflict (not a 200 form error).

        Example: user loaded scheduled form; meanwhile another editor
        completed the match. User posts status=cancelled (was valid
        for scheduled; not valid for completed). The pre-flight version
        check must intercept and render 409.
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        starting_version = match.version
        # Another editor completes the match.
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=4,
            away_goals=1,
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
            version=starting_version + 1,
        )
        # User submits cancelled (valid from scheduled, invalid from
        # completed). Must render 409 conflict, not a ChoiceField error.
        response = client.post(
            self._url(tournament, match),
            {
                "version": starting_version,
                "status": "cancelled",
                "home_goals": "",
                "away_goals": "",
                "forfeit_side": "",
                "comment": "wanted to cancel",
            },
        )
        assert response.status_code == 409
        assert b"wanted to cancel" in response.content

    def test_keep_mine_illegal_transition_surfaces_state_machine_error(self, client):
        """keep_mine must not be silently blocked by ChoiceField.
        If the state machine forbids the original user's status
        (e.g. user=forfeited vs current=completed), the shadow
        validation must surface the clear state-machine error —
        not a ChoiceField 'Select a valid choice' error.
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        # Other editor completes the match.
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=4,
            away_goals=1,
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
            version=match.version + 1,
        )
        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version + 1,
                "status": "forfeited",
                "home_goals": "0",
                "away_goals": "0",
                "forfeit_side": "home",
                "comment": "",
                "resolution": "keep_mine",
            },
        )
        # State-machine error — not a ChoiceField error.
        assert response.status_code == 200  # re-render with error
        content = response.content.decode().lower()
        # Should reference the illegal transition, not "select a valid choice".
        assert "transition" in content or "reopen" in content
        assert "select a valid choice" not in content

    def test_keep_mine_on_terminal_match_does_not_bypass_reopen_guard(self, client):
        """HIGH correctness: resolution=keep_mine on a terminal match
        must NOT bypass the "host must reopen" guard. Previously the
        resolution dispatch ran before the terminal check, allowing a
        forged POST with resolution=keep_mine and user_status=cancelled
        on an already-cancelled match to pass through: shadow validation
        allows cancelled→cancelled (identity), CAS ran, version bumped,
        comment rewritten, reported_by nullified.
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.CANCELLED,
            version=match.version + 1,
        )
        match.refresh_from_db()
        version_before = match.version
        comment_before = match.comment
        response = client.post(
            self._url(tournament, match),
            {
                "version": version_before,
                "status": "cancelled",
                "home_goals": "",
                "away_goals": "",
                "forfeit_side": "",
                "comment": "ATTACKER_MARKER",
                "resolution": "keep_mine",
            },
        )
        assert response.status_code == 302  # redirect, not CAS-write
        match.refresh_from_db()
        assert match.version == version_before  # not bumped
        assert match.comment == comment_before  # not rewritten
        assert "ATTACKER_MARKER" not in (match.comment or "")

    def test_use_theirs_on_terminal_match_still_redirects(self, client):
        """Sanity: use_theirs is idempotent and safe on terminal matches
        — but should follow the reopen-required flow, not silently
        succeed with "Kept the existing result".
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.CANCELLED,
            version=match.version + 1,
        )
        response = client.post(
            self._url(tournament, match),
            {
                "version": match.version + 1,
                "resolution": "use_theirs",
            },
        )
        # Either redirect path is fine; the critical invariant is no
        # write AND no 500.
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.CANCELLED


class TestOptimisticLockRace:
    def test_two_editors_same_version_one_succeeds_one_409s_via_view(self, client):
        """End-to-end race through the view (not just the ORM
        primitive): two editors both hold version=v0, both submit
        completed scores. Exactly one commits (302); the other sees
        the 409 conflict page with its submission preserved.
        """
        tournament, match = _match_for_tournament()
        editor_a = UserFactory(email="racer-a@example.test")
        editor_b = UserFactory(email="racer-b@example.test")
        TournamentMembershipFactory(user=editor_a, tournament=tournament, role="editor")
        TournamentMembershipFactory(user=editor_b, tournament=tournament, role="editor")
        starting_version = match.version
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        payload_a = {
            "version": starting_version,
            "status": "completed",
            "home_goals": "3",
            "away_goals": "1",
            "forfeit_side": "",
            "comment": "A submission",
        }
        payload_b = {
            "version": starting_version,
            "status": "completed",
            "home_goals": "5",
            "away_goals": "0",
            "forfeit_side": "",
            "comment": "B submission",
        }
        # A submits first.
        client.force_login(editor_a)
        r_a = client.post(url, payload_a)
        # Then B (same starting_version).
        client.force_login(editor_b)
        r_b = client.post(url, payload_b)
        assert r_a.status_code == 302
        assert r_b.status_code == 409
        match.refresh_from_db()
        # A's values won.
        assert match.home_goals == 3
        assert match.away_goals == 1
        # B's conflict page preserves B's submission.
        b_content = r_b.content.decode()
        assert "B submission" in b_content
        assert "5" in b_content and "0" in b_content

    def test_two_cas_updates_with_same_version_only_one_wins(self, client):
        """Sequential but same-version CAS attempts: first wins, second
        returns zero rows updated — which is the signal the view uses
        to render the 409. No real threading needed; the contract is
        'filter(pk, version=v).update() returns 0 when v is stale'."""
        tournament, match = _match_for_tournament()
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        v0 = match.version

        first = Match.objects.filter(pk=match.pk, version=v0).update(
            home_goals=1,
            away_goals=0,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
            version=v0 + 1,
        )
        second = Match.objects.filter(pk=match.pk, version=v0).update(
            home_goals=2,
            away_goals=0,
            status="completed",
            home_points=tournament.points_win,
            away_points=tournament.points_loss,
            reported_by=editor,
            reported_at=timezone_now(),
            version=v0 + 1,
        )
        assert first == 1
        assert second == 0

        match.refresh_from_db()
        # First write wins.
        assert match.home_goals == 1
        assert match.version == v0 + 1


class TestVersionParsing:
    """Pin that _parse_submitted_version handles malformed input safely.

    A bogus version string (``"abc"``, empty, missing) must never 500.
    The implementation catches both ``TypeError`` and ``ValueError``
    from ``int(raw)`` and returns ``None``. (Python 3.14's ast accepts
    the legacy comma-separated ``except A, B:`` form as equivalent to
    the parenthesised tuple form — verified via disassembly and
    runtime test — so the two are interchangeable at the syntax level;
    this test pins the user-visible behaviour regardless of which
    spelling the source uses.)
    """

    def test_post_with_non_numeric_version_does_not_500(self, client):
        """Non-numeric version must not 500. Treated as 'unknown
        version' → version mismatch → conflict page (or terminal
        redirect / happy commit in benign cases).
        """
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.post(
            url,
            {
                "version": "not-a-number",
                "status": "completed",
                "home_goals": "1",
                "away_goals": "0",
                "forfeit_side": "",
                "comment": "",
            },
        )
        # Previously this would 500 because ValueError wasn't caught.
        # Now _parse_submitted_version returns None, which fails the
        # None != match.version check, so the terminal-check path
        # runs; since the match is scheduled (not terminal), the form
        # validates normally. A None != 0 still counts as stale in
        # our logic, so we render the conflict page. Either outcome
        # (conflict or happy commit) is acceptable — but NOT 500.
        assert response.status_code != 500
