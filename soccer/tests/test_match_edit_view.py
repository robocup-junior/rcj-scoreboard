from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


@pytest.fixture
def elim_match(league):
    return MatchFactory(stage=StageFactory(league=league, stage_type="single_elim"))


def _url(match):
    return reverse(
        "soccer:match_edit",
        kwargs={"slug": match.stage.league.tournament.slug, "code": match.code},
    )


def _dashboard(match):
    return reverse("tournament:dashboard", kwargs={"slug": match.stage.league.tournament.slug})


def _post(client, match, **overrides):
    data = {
        "version": match.version,
        "status": "completed",
        "home_goals": "2",
        "away_goals": "1",
        "forfeit_side": "",
        "comment": "",
        **overrides,
    }
    return client.post(_url(match), data)


def _write_elsewhere(match, reporter=None, **fields):
    """Another editor's write: bumps the version under the viewer's feet."""
    tournament = match.stage.league.tournament
    values = {
        "status": Match.Status.COMPLETED,
        "home_goals": 4,
        "away_goals": 1,
        "home_points": tournament.points_win,
        "away_points": tournament.points_loss,
        "reported_by": reporter,
        "reported_at": timezone.now(),
        "version": F("version") + 1,
        **fields,
    }
    Match.objects.filter(pk=match.pk).update(**values)


def _cancel_elsewhere(match):
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.CANCELLED, version=F("version") + 1
    )


# -- GET ------------------------------------------------------------------------------


def test_url_shape(match):
    slug = match.stage.league.tournament.slug
    # ``#`` is always percent-encoded; these sub-delimiters are not.
    assert _url(match) == f"/t/{slug}/matches/{quote(match.code, safe="!$&'()*+,;=/~:@")}/edit/"


def test_get_renders_form_with_allowed_statuses(editor_client, match):
    content = editor_client.get(_url(match)).content
    assert b'name="version"' in content
    assert b'type="hidden"' in content
    for status in (b"completed", b"forfeited", b"cancelled"):
        assert b'value="' + status + b'"' in content
    assert b'value="withdrawn_forfeit"' not in content


def test_get_terminal_match_renders_readonly(editor_client, match):
    Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
    response = editor_client.get(_url(match))
    assert response.status_code == 200
    assert b"terminal" in response.content.lower()
    assert b'name="version"' not in response.content


@pytest.mark.parametrize("terminal", [False, True])
def test_scheduled_start_renders_in_tournament_timezone(editor_client, tournament, match, terminal):
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])
    # 23:30 UTC on the 27th is 08:30 on the 28th in Tokyo.
    fields = {"scheduled_start": datetime(2026, 6, 27, 23, 30, tzinfo=UTC)}
    if terminal:
        fields["status"] = Match.Status.CANCELLED
    Match.objects.filter(pk=match.pk).update(**fields)
    content = editor_client.get(_url(match)).content
    assert b"Scheduled: 2026-06-28 08:30" in content
    assert b"2026-06-27 23:30" not in content


def test_get_completed_match_shows_per_team_confirmation(editor_client, editor, match):
    _write_elsewhere(match, editor, home_confirmed=True, away_confirmed=False)
    content = editor_client.get(_url(match)).content
    assert b'data-confirmation="home"' in content
    assert b'data-confirmation="away"' in content
    assert b"Team confirmed" in content
    assert b"Not confirmed" in content


def test_get_scheduled_match_hides_confirmation(editor_client, match):
    assert b"data-confirmation" not in editor_client.get(_url(match)).content


# -- Permissions ------------------------------------------------------------------------


def test_private_tournament_access_matrix(client_for, match):
    # Private slugs 404 (never a login redirect) so their existence does not leak.
    assert_access(client_for, _url(match), anon=404, viewer=404, editor=200, host=200)


def test_public_tournament_anonymous_redirects_to_login(client_for, public_tournament, match):
    assert_access(client_for, _url(match), anon="login")


def test_match_is_scoped_to_url_tournament(client, match):
    other = TournamentFactory(is_public=True)
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=other, role="editor")
    client.force_login(editor)
    url = reverse("soccer:match_edit", kwargs={"slug": other.slug, "code": match.code})
    assert client.get(url).status_code == 404


# -- Successful writes ------------------------------------------------------------------


def test_completed_submit_persists_result_and_audits(editor_client, editor, match, tournament):
    before = match.updated_at
    response = _post(editor_client, match, home_goals=3, away_goals=1)
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert (match.home_goals, match.away_goals) == (3, 1)
    assert (match.home_points, match.away_points) == (tournament.points_win, tournament.points_loss)
    assert match.reported_by == editor
    assert match.reported_at is not None
    assert match.version == 1
    # The CAS bypasses auto_now and the auditlog signal, so both are written explicitly.
    assert before < match.updated_at
    assert timezone.now() - match.updated_at < timedelta(seconds=5)
    entry = (
        LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Match), object_pk=str(match.pk)
        )
        .order_by("-timestamp")
        .first()
    )
    assert entry.action == LogEntry.Action.UPDATE
    assert entry.actor == editor
    assert {"version", "updated_at", "status"} <= set(entry.changes_dict)


def test_amend_clears_referee_confirmations(editor_client, editor, match):
    _write_elsewhere(match, editor, home_confirmed=True, away_confirmed=True)
    match.refresh_from_db()
    assert _post(editor_client, match, home_goals=3, away_goals=1).status_code == 302
    match.refresh_from_db()
    assert match.home_goals == 3
    assert match.home_confirmed is False
    assert match.away_confirmed is False


def test_cancel_clears_result_fields(editor_client, match):
    response = _post(editor_client, match, status="cancelled", home_goals="", away_goals="")
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.CANCELLED
    assert match.home_goals is match.away_goals is None
    assert match.home_points is match.away_points is None


@pytest.mark.parametrize(("side", "home_wins"), [("home", False), ("away", True)])
def test_forfeit_awards_points_to_the_other_side(editor_client, match, tournament, side, home_wins):
    response = _post(
        editor_client, match, status="forfeited", forfeit_side=side, home_goals="0", away_goals="0"
    )
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.FORFEITED
    win = tournament.points_win
    assert (match.home_points, match.away_points) == ((win, 0) if home_wins else (0, win))


@pytest.mark.parametrize(
    "error", [FixtureGenerationError("downstream corruption"), ValidationError("must differ")]
)
def test_propagation_failure_keeps_feeder_result(editor_client, match, error):
    with patch("soccer.services.match_writes.resolve_downstream_placeholders", side_effect=error):
        response = _post(editor_client, match, home_goals=3, away_goals=1)
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert match.home_goals == 3
    assert match.version == 1


def test_completed_submit_propagates_to_real_downstream_match(client):
    tournament = TournamentFactory(is_public=True, has_third_place_match=False)
    stage = StageFactory(
        league=LeagueFactory(tournament=tournament), stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed)
    by_label = {m.code.rsplit(":", 1)[-1]: m for m in generate_single_elim(stage)}
    semi, final = by_label["SF1"], by_label["F"]
    assert final.home_team is None
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
    client.force_login(editor)

    assert _post(client, semi, home_goals="3", away_goals="1").status_code == 302
    final.refresh_from_db()
    assert final.home_team_id == semi.home_team_id


# -- Validation -------------------------------------------------------------------------


def test_completed_without_goals_rerenders_with_errors(editor_client, match):
    response = _post(editor_client, match, home_goals="", away_goals="")
    assert response.status_code == 400
    assert b"Required for this status." in response.content
    content = response.content.decode()
    assert "data-error-summary" in content
    assert '<a href="#id_home_goals" class="alert-link">' in content
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert match.version == 0


def test_forged_status_outside_allowed_choices_is_rejected(editor_client, editor, match):
    _write_elsewhere(match, editor, version=0)
    match.refresh_from_db()
    assert _post(editor_client, match, status="scheduled").status_code == 400
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def test_single_elim_tie_is_rejected_by_model_invariant(editor_client, elim_match):
    response = _post(editor_client, elim_match, home_goals="3", away_goals="3")
    assert response.status_code == 400
    assert b"winner" in response.content.lower()
    elim_match.refresh_from_db()
    assert elim_match.status == Match.Status.SCHEDULED


def test_model_error_on_unexposed_field_becomes_non_field_error(editor_client, match, monkeypatch):
    monkeypatch.setattr(Match, "_validation_errors", lambda self: {"code": ["duplicate code"]})
    response = _post(editor_client, match)
    assert response.status_code == 400
    content = response.content.decode()
    # Shown once, in the "Not saved" summary.
    assert "data-error-summary" in content
    assert content.count("duplicate code") == 1
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


# -- Conflicts --------------------------------------------------------------------------


def test_second_editor_on_same_version_gets_409_with_both_values(client, tournament, match):
    alice = UserFactory(email="alice@example.test")
    bob = UserFactory(email="bob@example.test")
    for user in (alice, bob):
        TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    client.force_login(alice)
    assert _post(client, match, home_goals="5", away_goals="2").status_code == 302

    client.force_login(bob)
    response = _post(client, match, home_goals="6", away_goals="3", comment="B thinks 6:3")
    assert response.status_code == 409
    content = response.content.decode()
    assert "alice@example.test" in content
    assert "B thinks 6:3" in content
    # The hidden version now carries v1 so a resubmit lines up.
    assert 'value="1"' in content
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (5, 2)


def test_conflict_banner_never_names_the_viewer(editor_client, editor, match):
    _write_elsewhere(match, editor)
    LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Match), object_pk=str(match.pk)
    ).delete()
    response = _post(editor_client, match, home_goals="2", away_goals="2")
    assert response.status_code == 409
    content = response.content.decode()
    # The nav shows the viewer's email, so check the banner phrases only.
    assert "updated by <strong>another editor</strong>" in content
    assert "Current (from another editor)" in content
    assert "updated by <strong>" + editor.email not in content


@pytest.mark.parametrize("resolution", ["manual", "keep_mine"])
def test_resubmit_at_current_version_saves(editor_client, editor, match, resolution):
    _write_elsewhere(match, editor)
    match.refresh_from_db()
    response = _post(
        editor_client, match, home_goals="9", away_goals="0", comment="mine", resolution=resolution
    )
    assert response.status_code == 302
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals, match.comment) == (9, 0, "mine")
    assert match.version == 2


def test_use_theirs_writes_nothing(editor_client, editor, match):
    _write_elsewhere(match, editor)
    match.refresh_from_db()
    response = _post(editor_client, match, home_goals="9", resolution="use_theirs")
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.version == 1
    assert match.home_goals == 4


def test_unknown_resolution_is_treated_as_manual(editor_client, match, caplog):
    assert _post(editor_client, match, resolution="bogus").status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert any("Unknown resolution" in record.message for record in caplog.records)


def test_keep_mine_still_runs_shadow_validation(editor_client, editor, elim_match):
    _write_elsewhere(elim_match, editor, home_goals=1, away_goals=0)
    elim_match.refresh_from_db()
    response = _post(
        editor_client, elim_match, home_goals="3", away_goals="3", resolution="keep_mine"
    )
    assert response.status_code == 400
    assert b"winner" in response.content.lower()
    elim_match.refresh_from_db()
    assert (elim_match.home_goals, elim_match.away_goals) == (1, 0)


def test_keep_mine_illegal_transition_shows_state_machine_error(editor_client, editor, match):
    _write_elsewhere(match, editor)
    match.refresh_from_db()
    response = _post(
        editor_client,
        match,
        status="forfeited",
        home_goals="0",
        away_goals="0",
        forfeit_side="home",
        resolution="keep_mine",
    )
    assert response.status_code == 400
    content = response.content.decode().lower()
    assert "transition" in content or "reopen" in content
    assert "select a valid choice" not in content


def test_stale_submit_with_now_illegal_status_is_a_conflict(editor_client, editor, match):
    _write_elsewhere(match, editor)
    response = _post(
        editor_client,
        match,
        status="cancelled",
        home_goals="",
        away_goals="",
        comment="wanted to cancel",
    )
    assert response.status_code == 409
    assert b"wanted to cancel" in response.content


def test_stale_submit_to_now_cancelled_match_is_a_conflict(editor_client, match):
    _cancel_elsewhere(match)
    response = _post(editor_client, match, home_goals="4", comment="I wanted to complete this!")
    assert response.status_code == 409
    assert b"I wanted to complete this!" in response.content
    assert b"cancelled" in response.content.lower()


@pytest.mark.parametrize("version", ["not-a-number", ""])
def test_unusable_version_is_a_form_error_not_a_conflict(editor_client, match, version):
    response = _post(editor_client, match, version=version)
    assert response.status_code == 400
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert match.version == 0


def test_unusable_version_on_terminal_match_redirects(editor_client, match):
    _cancel_elsewhere(match)
    response = _post(editor_client, match, version="not-a-number")
    assert response.status_code == 302
    assert response["Location"] == _dashboard(match)


@pytest.mark.parametrize("resolution", ["manual", "keep_mine", "use_theirs"])
def test_terminal_match_is_never_written(editor_client, match, resolution):
    # A forged keep_mine must not bump the version through cancelled->cancelled.
    _cancel_elsewhere(match)
    match.refresh_from_db()
    response = _post(
        editor_client,
        match,
        status="cancelled",
        home_goals="",
        away_goals="",
        comment="ATTACKER_MARKER",
        resolution=resolution,
    )
    assert response.status_code == 302
    assert response["Location"] == _dashboard(match)
    match.refresh_from_db()
    assert match.status == Match.Status.CANCELLED
    assert match.version == 1
    assert match.comment == ""
