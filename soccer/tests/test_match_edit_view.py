import re
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.publish import matches as publishing
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
)
from soccer.tests.match_edit_view_helpers import _post, _url, _write_elsewhere
from soccer.tests.match_edit_view_helpers import match as match
from tests.audit_guard import unlogged_writes
from tests.facets import facet
from tests.helpers import assert_access, make_caller, make_scorer

pytestmark = pytest.mark.django_db


def _dashboard(match):
    return reverse("tournament:dashboard", kwargs={"slug": match.stage.league.tournament.slug})


def _cancel_elsewhere(match):
    with unlogged_writes("stands in for a concurrent writer"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.CANCELLED, version=F("version") + 1
        )


def facet_the_edit_page(scorer_client, client_for, scorer, tournament, match):
    """The form, its read-only variants and who may open it. Facets share one world."""
    with facet(
        scorer_client, match
    ):  # a scheduled match offers the allowed statuses, no confirmation
        content = scorer_client.get(_url(match)).content
        assert b'name="version"' in content
        assert b'type="hidden"' in content
        for status in (b"completed", b"forfeited", b"cancelled"):
            assert b'value="' + status + b'"' in content
        assert b'value="withdrawn_forfeit"' not in content
        assert b"data-confirmation" not in content

    with facet(scorer_client, match):  # a terminal match renders read-only
        with unlogged_writes("test data: a cancelled match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        response = scorer_client.get(_url(match))
        assert response.status_code == 200
        assert b"terminal" in response.content.lower()
        assert b'name="version"' not in response.content

    with facet(
        scorer_client, match, tournament
    ):  # the scheduled start shows in the tournament's timezone
        tournament.timezone = "Asia/Tokyo"
        tournament.save(update_fields=["timezone"])
        # 23:30 UTC on the 27th is 08:30 on the 28th in Tokyo.
        fields = {"scheduled_start": datetime(2026, 6, 27, 23, 30, tzinfo=UTC)}
        with unlogged_writes("test data: a scheduled start"):
            Match.objects.filter(pk=match.pk).update(**fields)
        assert b"Scheduled: Sun 28 Jun 08:30 JST" in scorer_client.get(_url(match)).content
        with unlogged_writes("test data: a cancelled match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        assert b"Scheduled: Sun 28 Jun 08:30 JST" in scorer_client.get(_url(match)).content

    with facet(scorer_client, match):  # a completed match shows each team's confirmation
        _write_elsewhere(match, scorer, home_confirmed=True, away_confirmed=False)
        content = scorer_client.get(_url(match)).content
        assert b'data-confirmation="home"' in content
        assert b'data-confirmation="away"' in content
        assert b"Team confirmed" in content
        assert b"Not confirmed" in content

    # Signed-out callers are sent to sign in; signed-in unlinked callers get a 404.
    assert_access(client_for, _url(match), anon="login", viewer=404, scorer=200, host=200)

    with facet(scorer_client):  # the match is scoped to the tournament in the URL
        other = TournamentFactory(is_public=True)
        scorer_client.force_login(make_scorer(other))
        url = reverse("soccer:match_edit", kwargs={"slug": other.slug, "number": match.number})
        assert scorer_client.get(url).status_code == 404


def facet_saving_a_result(client, scorer, tournament, stage, match):
    """Completed, cancelled and forfeited saves; the audit entry; downstream propagation."""
    login = lambda user: client.force_login(user)  # noqa: E731
    login(scorer)

    with facet(client, match):  # a comment marks its team (or none when blank)
        for comment, expected in [("Home bumper is loose", (True, False)), ("  ", (False, False))]:
            _post(client, match, comment=comment, comment_teams=[match.home_team_id])
            match.refresh_from_db()
            assert (match.comment_about_home, match.comment_about_away) == expected
            with unlogged_writes("test data: back to scheduled"):
                Match.objects.filter(pk=match.pk).update(status=Match.Status.SCHEDULED, version=0)
            match.refresh_from_db()

    with facet(client, match):  # a completed submit stores the result and audits
        before = match.updated_at
        response = _post(client, match, home_goals=3, away_goals=1)
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert (match.home_goals, match.away_goals) == (3, 1)
        assert (match.home_points, match.away_points) == (
            tournament.points_win,
            tournament.points_loss,
        )
        assert match.reported_by == scorer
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
        assert entry.actor == scorer
        assert {"updated_at", "status"} <= set(entry.changes_dict)
        assert "version" not in entry.changes_dict

    with facet(client, match):  # an amend clears the referees' confirmations
        _write_elsewhere(match, scorer, home_confirmed=True, away_confirmed=True)
        match.refresh_from_db()
        assert _post(client, match, home_goals=3, away_goals=1).status_code == 302
        match.refresh_from_db()
        assert match.home_goals == 3
        assert match.home_confirmed is False
        assert match.away_confirmed is False

    with facet(client, match):  # cancelling clears the result fields
        response = _post(client, match, status="cancelled", home_goals="", away_goals="")
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.CANCELLED
        assert match.home_goals is match.away_goals is None
        assert match.home_points is match.away_points is None

    for side, home_wins in [("home", False), ("away", True)]:
        with facet(client, match):  # a forfeit awards the points to the other side
            response = _post(
                client,
                match,
                status="forfeited",
                forfeit_side=side,
                home_goals="0",
                away_goals="0",
            )
            assert response.status_code == 302
            match.refresh_from_db()
            assert match.status == Match.Status.FORFEITED
            win = tournament.points_win
            assert (match.home_points, match.away_points) == ((win, 0) if home_wins else (0, win))

    for error in [FixtureGenerationError("downstream corruption"), ValidationError("must differ")]:
        with facet(client, match):  # a failing propagation keeps the feeder's result
            with patch(
                "soccer.services.match_writes.resolve_downstream_placeholders", side_effect=error
            ):
                response = _post(client, match, home_goals=3, away_goals=1)
            assert response.status_code == 302
            match.refresh_from_db()
            assert match.status == Match.Status.COMPLETED
            assert match.home_goals == 3
            assert match.version == 1

    with facet(client):  # a completed semi-final fills the real final
        elim = StageFactory(
            league=LeagueFactory(tournament=tournament), stage_type=STAGE_TYPE_SINGLE_ELIM
        )
        SoccerStageConfigFactory(stage=elim, se_bracket_size=4, third_place_match=False)
        for seed in range(1, 5):
            StageEntryFactory(stage=elim, seed=seed)
        by_label = {m.code.rsplit(":", 1)[-1]: m for m in generate_single_elim(elim)}
        semi, final = by_label["SF1"], by_label["F"]
        assert final.home_team is None
        assert _post(client, semi, home_goals="3", away_goals="1").status_code == 302
        final.refresh_from_db()
        assert final.home_team_id == semi.home_team_id

    with facet(client):  # cancelling a published match reminds the host, once, in the page
        published = MatchFactory(stage=stage, visibility="internal", scheduled_start=timezone.now())
        publishing.publish_quietly(Match.objects.filter(pk=published.pk))  # with its snapshot
        published.refresh_from_db()
        user = UserFactory()
        MatchRefereeFactory(
            match=published, referee=RefereeFactory(tournament=tournament, person__user=user)
        )
        login(user)
        response = _post(client, published, status="cancelled", home_goals="", away_goals="")
        page = client.get(response["Location"]).content.decode()
        assert "Remember to publish this change so teams get notified." in page
        # An in-page dialog, not a flash message; shown once; no link for someone who cannot publish.
        assert '<dialog id="publish-reminder"' in page
        assert page.count("Remember to publish this change") == 1  # not also a flash message
        assert "data-publish-reminder-go" not in page
        assert "publish-reminder" not in client.get(response["Location"]).content.decode()
        published.refresh_from_db()
        assert published.status == Match.Status.CANCELLED
        login(scorer)

    with facet(client):  # an internal match shows no reminder
        internal = MatchFactory(stage=stage, visibility="internal")
        response = _post(client, internal, status="cancelled", home_goals="", away_goals="")
        assert "Remember to publish" not in client.get(response["Location"]).content.decode()


def facet_validation_errors(scorer_client, scorer, league, match, monkeypatch):
    with facet(scorer_client, match):  # completed without goals
        response = _post(scorer_client, match, home_goals="", away_goals="")
        assert response.status_code == 400
        assert b"Required for this status." in response.content
        content = response.content.decode()
        assert "data-error-summary" in content
        assert '<a href="#id_home_goals" class="alert-link jump-link">' in content
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED
        assert match.version == 0

    with facet(scorer_client, match):  # a forged status outside the allowed choices
        _write_elsewhere(match, scorer, version=0)
        match.refresh_from_db()
        assert _post(scorer_client, match, status="scheduled").status_code == 400
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    with facet(scorer_client):  # a single-elimination tie is refused by the model invariant
        elim = MatchFactory(stage=StageFactory(league=league, stage_type="single_elim"))
        response = _post(scorer_client, elim, home_goals="3", away_goals="3")
        assert response.status_code == 400
        assert b"winner" in response.content.lower()
        elim.refresh_from_db()
        assert elim.status == Match.Status.SCHEDULED

    with facet(
        scorer_client, match
    ):  # a model error on a field the form does not show is a non-field error
        with monkeypatch.context() as patched:
            patched.setattr(Match, "_validation_errors", lambda self: {"code": ["duplicate code"]})
            response = _post(scorer_client, match)
        assert response.status_code == 400
        content = response.content.decode()
        assert "data-error-summary" in content
        assert content.count("duplicate code") == 1  # shown once, in the "Not saved" summary
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED


def facet_conflicting_edits(client, scorer, tournament, league, match, caplog):
    """Stale submits: the 409 page, the three resolutions and the terminal guard."""
    client.force_login(scorer)

    with facet(client, match):  # the second scorer on the same version gets a 409 with both values
        alice = UserFactory(email="alice@example.test")
        bob = UserFactory(email="bob@example.test")
        for user in (alice, bob):
            make_scorer(tournament, user)
        client.force_login(alice)
        assert _post(client, match, home_goals="5", away_goals="2").status_code == 302
        client.force_login(bob)
        response = _post(client, match, home_goals="6", away_goals="3", comment="B thinks 6:3")
        assert response.status_code == 409
        content = response.content.decode()
        assert "alice@example.test" in content
        assert "B thinks 6:3" in content
        assert 'value="1"' in content  # the hidden version now carries v1 so a resubmit lines up
        match.refresh_from_db()
        assert (match.home_goals, match.away_goals) == (5, 2)
        client.force_login(scorer)

    with facet(client, match):  # the banner never names the viewer
        _write_elsewhere(match, scorer)
        LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Match), object_pk=str(match.pk)
        ).delete()
        response = _post(client, match, home_goals="2", away_goals="2")
        assert response.status_code == 409
        content = response.content.decode()
        # The nav shows the viewer's email, so check the banner phrases only.
        assert "updated by <strong>another user</strong>" in content
        assert "Current (from another user)" in content
        assert "updated by <strong>" + scorer.email not in content

    for resolution in ["manual", "keep_mine"]:
        with facet(client, match):  # a resubmit at the current version saves
            _write_elsewhere(match, scorer)
            match.refresh_from_db()
            response = _post(
                client, match, home_goals="9", away_goals="0", comment="mine", resolution=resolution
            )
            assert response.status_code == 302
            match.refresh_from_db()
            assert (match.home_goals, match.away_goals, match.comment) == (9, 0, "mine")
            assert match.version == 2

    with facet(client, match):  # a save that loses the race offers the current version
        from soccer.views import match_edit

        real = match_edit.commit_match_result_cas

        def race(**kwargs):
            _write_elsewhere(match, scorer)
            return real(**kwargs)

        with patch.object(match_edit, "commit_match_result_cas", race):
            lost = _post(client, match, home_goals="9", away_goals="0", comment="mine")
        assert lost.status_code == 409
        version = lost.context["form"]["version"].value()
        assert version == "1"
        response = _post(
            client, match, version=version, home_goals="9", away_goals="0", resolution="keep_mine"
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert (match.home_goals, match.version) == (9, 2)

    with facet(client, match):  # use_theirs writes nothing
        _write_elsewhere(match, scorer)
        match.refresh_from_db()
        response = _post(client, match, home_goals="9", resolution="use_theirs")
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.version == 1
        assert match.home_goals == 4

    with facet(client, match):  # an unknown resolution is treated as manual
        assert _post(client, match, resolution="bogus").status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert any("Unknown resolution" in record.message for record in caplog.records)

    with facet(client):  # keep_mine still runs the shadow validation
        elim = MatchFactory(stage=StageFactory(league=league, stage_type="single_elim"))
        _write_elsewhere(elim, scorer, home_goals=1, away_goals=0)
        elim.refresh_from_db()
        response = _post(client, elim, home_goals="3", away_goals="3", resolution="keep_mine")
        assert response.status_code == 400
        assert b"winner" in response.content.lower()
        elim.refresh_from_db()
        assert (elim.home_goals, elim.away_goals) == (1, 0)

    with facet(client, match):  # keep_mine into an illegal transition shows the state machine error
        _write_elsewhere(match, scorer)
        match.refresh_from_db()
        response = _post(
            client,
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

    with facet(client, match):  # a stale submit whose status is now illegal is a conflict
        _write_elsewhere(match, scorer)
        response = _post(
            client,
            match,
            status="cancelled",
            home_goals="",
            away_goals="",
            comment="wanted to cancel",
        )
        assert response.status_code == 409
        assert b"wanted to cancel" in response.content

    with facet(client, match):  # a stale submit to a now cancelled match is a conflict
        _cancel_elsewhere(match)
        response = _post(client, match, home_goals="4", comment="I wanted to complete this!")
        assert response.status_code == 409
        assert b"I wanted to complete this!" in response.content
        assert b"cancelled" in response.content.lower()

    for resolution in ["manual", "keep_mine"]:
        with facet(match):  # a terminal match is never written (a forged keep_mine bumps nothing)
            _cancel_elsewhere(match)
            match.refresh_from_db()
            response = _post(
                client,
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

    with facet(
        client, match
    ):  # my awarded points are shown on the conflict page and kept by keep_mine
        _write_elsewhere(match, scorer, home_points=7, away_points=1)
        stale = _post(
            client, match, home_goals="6", away_goals="3", home_points="5", away_points="2"
        )
        assert stale.status_code == 409
        page = stale.content.decode()
        # Only the two buttons: my entry travels in hidden fields, not an editable form.
        assert re.search(r'type="hidden" name="home_points" value="5"', page)
        assert "Home points</th><td>5</td>" in page
        assert "Away points</th><td>2</td>" in page
        assert not re.search(r'name="home_points"[^>]*value="7"', page)
        match.refresh_from_db()
        response = _post(
            client,
            match,
            home_goals="6",
            away_goals="3",
            home_points="5",
            away_points="2",
            resolution="keep_mine",
            confirm=["points_mismatch"],
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert (match.home_points, match.away_points) == (5, 2)


def facet_device_time(scorer_client, scorer, match):
    """The scorer's device clock is stored, carried through a conflict and ignored when bad."""
    with facet(scorer_client, match):
        _post(scorer_client, match, device_submitted_at="2026-11-03T13:05:09.123Z")
        match.refresh_from_db()
        assert match.device_submitted_at is not None
        assert match.device_submitted_at.year == 2026
        assert "data-device-time" in scorer_client.get(_url(match)).content.decode()

    with facet(scorer_client, match):  # the conflict page carries it through keep_mine
        _write_elsewhere(match, scorer)
        stale = _post(
            scorer_client,
            match,
            home_goals="6",
            away_goals="3",
            device_submitted_at="2026-11-03T13:05:09+01:00",
        )
        assert stale.status_code == 409
        page = stale.content.decode()
        assert 'name="my_device_submitted_at" value="2026-11-03T12:05:09+00:00"' in page
        match.refresh_from_db()
        assert match.device_submitted_at is None  # the lost entry stored nothing
        # "Keep mine" posts the page's form: the first press's clock, not a new one.
        response = _post(
            scorer_client,
            match,
            home_goals="6",
            away_goals="3",
            resolution="keep_mine",
            my_device_submitted_at="2026-11-03T12:05:09+00:00",
            device_submitted_at="2026-11-03T12:09:00+00:00",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert (match.home_goals, match.device_submitted_at.isoformat()) == (
            6,
            "2026-11-03T12:05:09+00:00",
        )

    with facet(scorer_client, match):  # use_theirs keeps their device time
        _write_elsewhere(
            match, scorer, device_submitted_at=datetime(2026, 11, 3, 11, 0, tzinfo=UTC)
        )
        response = _post(
            scorer_client,
            match,
            home_goals="6",
            away_goals="3",
            resolution="use_theirs",
            my_device_submitted_at="2026-11-03T12:05:09+00:00",
            device_submitted_at="2026-11-03T12:09:00+00:00",
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.device_submitted_at.isoformat() == "2026-11-03T11:00:00+00:00"

    with facet(
        scorer_client, match
    ):  # a bad device time is dropped on the conflict page and by the form
        _write_elsewhere(match, scorer)
        page = _post(scorer_client, match, device_submitted_at="junk").content.decode()
        assert 'name="my_device_submitted_at" value=""' in page
    with facet(scorer_client, match):
        response = _post(scorer_client, match, device_submitted_at="not a time")
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED and match.device_submitted_at is None


def _progress(match):
    league = match.stage.league
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": match.stage_id}
    return reverse("soccer:stage_progress", kwargs=kwargs)


def test_a_score_typed_on_a_scheduled_match_is_asked_about(host_client, match):
    response = _post(host_client, match, status="scheduled")
    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="typed_score" value="complete"' in content
    assert 'name="typed_score" value="discard"' in content
    match.refresh_from_db()
    assert (match.status, match.home_goals, match.version) == (Match.Status.SCHEDULED, None, 0)


@pytest.mark.parametrize(
    "answer, posted, status, goals",
    [
        ("complete", "scheduled", Match.Status.COMPLETED, (2, 1)),
        ("discard", "scheduled", Match.Status.SCHEDULED, (None, None)),
        # The status was changed while the question was open: a button still does what it says.
        ("complete", "cancelled", Match.Status.COMPLETED, (2, 1)),
        ("discard", "completed", Match.Status.SCHEDULED, (None, None)),
    ],
)
def test_the_answer_about_a_typed_score_saves_and_lands_on_progress(
    host_client, match, answer, posted, status, goals
):
    response = _post(host_client, match, status=posted, typed_score=answer)
    assert response.status_code == 302
    assert response["Location"] == _progress(match)
    match.refresh_from_db()
    assert (match.status, match.home_goals, match.away_goals) == (status, *goals)
    expected = (
        f"Saved: {match.home_team.name} 2:1 {match.away_team.name} ({match.code})."
        if answer == "complete"
        else f"Saved {match.code} without a result (status Scheduled)."
    )
    assert expected in [str(m) for m in get_messages(response.wsgi_request)]


@pytest.mark.parametrize("resolution", ["manual", "keep_mine"])
def test_completing_one_typed_score_requires_the_other(host_client, match, resolution):
    response = _post(
        host_client,
        match,
        status="scheduled",
        away_goals="",
        typed_score="complete",
        resolution=resolution,
    )
    assert response.status_code == 400
    assert b"Required for this status." in response.content
    # The goal can be typed there, and "Keep mine" stays the way it is saved.
    assert response.context["form"]["away_goals"].errors
    kept = b'name="resolution" value="keep_mine"' in response.content
    assert kept == (resolution == "keep_mine")
    match.refresh_from_db()
    assert match.version == 0


def test_a_question_after_completing_a_typed_score_shows_the_status_completed(host_client, match):
    cap = match.stage.league.scoring().goal_diff_cap
    score = {"home_goals": str(cap + 1), "away_goals": "1"}
    response = _post(host_client, match, status="scheduled", typed_score="complete", **score)
    assert response.status_code == 200
    assert [w["code"] for w in response.context["pending_warnings"]] == ["at_cap"]
    shown = response.context["form"]
    assert shown["status"].value() == Match.Status.COMPLETED
    # What the page shows is what its resend saves: no hidden answer travels beside it.
    assert b'name="typed_score"' not in response.content
    resend = _post(host_client, match, status=shown["status"].value(), confirm="at_cap", **score)
    assert resend.status_code == 302
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.COMPLETED, cap + 1)


def _open_sides(match, *sides):
    with unlogged_writes("test data: sides not decided yet"):
        Match.objects.filter(pk=match.pk).update(
            **{f"{side}_team": None for side in sides},
            **{f"{side}_placeholder": "TBD" for side in sides},
        )


def _refused(response):
    errors = response.context["form"].errors.get("status", [])
    return any("does not have both teams yet" in error for error in errors)


@pytest.mark.parametrize(
    "sides, posted",
    [
        (("home", "away"), {}),
        (("away",), {}),
        (("home",), {"status": "forfeited", "forfeit_side": "home"}),
        (("home", "away"), {"status": "scheduled", "typed_score": "complete"}),
        (("away",), {"resolution": "keep_mine"}),
        (("home", "away"), {"status": "scheduled"}),  # typed goals: no "Completed" offer
    ],
)
def test_no_result_is_saved_without_both_teams(host_client, match, sides, posted):
    _open_sides(match, *sides)
    response = _post(host_client, match, **posted)
    assert response.status_code == 400
    assert _refused(response)
    assert response.context["form"]["home_goals"].value() == "2"  # what was typed stays
    match.refresh_from_db()
    assert (match.status, match.home_goals, match.version) == (Match.Status.SCHEDULED, None, 0)


def test_a_knockout_final_takes_no_result_before_its_semi_finals(host_client, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage)
    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed)
    generate_single_elim(stage)
    final = Match.objects.filter(stage=stage, home_team=None, away_team=None).first()
    assert _refused(_post(host_client, final))


def test_teams_taken_out_while_saving_stop_the_write(host_client, match):
    def take_out(*args):
        _open_sides(match, "away")
        return {}

    with patch("soccer.views.match_edit.shadow_validate_match_payload", take_out):
        assert _post(host_client, match).status_code == 409
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.SCHEDULED, None)


def test_a_bad_row_can_still_be_reopened_and_edited(host_client, scorer, match):
    _write_elsewhere(match, scorer)
    _open_sides(match, "home", "away")
    match.refresh_from_db()
    slug = match.stage.league.tournament.slug
    url = reverse("soccer:match_reopen", kwargs={"slug": slug, "number": match.number})
    assert host_client.post(url, {"version": match.version}).status_code == 302
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.SCHEDULED, None)
    response = _post(host_client, match, status="cancelled", home_goals="", away_goals="")
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.CANCELLED


def test_a_referee_who_cannot_open_progress_lands_on_the_dashboard(client, tournament, stage):
    match = MatchFactory(stage=stage, scheduled_start=timezone.now())  # referees need a time
    client.force_login(make_caller("assigned_referee", tournament, match=match))
    response = _post(client, match)
    assert response.status_code == 302
    assert response["Location"] == _dashboard(match)


@pytest.mark.parametrize(
    ("route", "kwarg", "missing"),
    [
        ("soccer:match_edit", "number", 9999),  # result staff or the match's referees
        ("soccer:match_schedule", "number", 9999),  # a capability in the match's league
        ("soccer:match_entry_row", "ref", "9999"),  # looked up by number or code
        ("soccer:match_code_redirect", "code", "ZZ#9:99"),  # the old code addresses
    ],
)
def test_an_account_with_no_role_cannot_tell_a_match_from_a_missing_one(
    viewer_client, client_for, tournament, match, route, kwarg, missing
):
    tournament.is_public = True  # a private tournament is a 404 for this caller either way
    tournament.save()

    def url(value):
        return reverse(route, kwargs={"slug": tournament.slug, kwarg: value})

    there = viewer_client.get(url(match.code if kwarg == "code" else match.number))
    gone = viewer_client.get(url(missing))
    assert (there.status_code, gone.status_code) == (403, 403)
    assert there.context["exception"] == gone.context["exception"]  # the reason on the page
    assert client_for("host").get(url(missing)).status_code == 404  # staff are told as before


@pytest.mark.django_db
def test_scenarios_part_1(request, scorer, tournament, match):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 1 of 2.)"""
    with facet(request, scorer, tournament, match) as get:  # saving_a_result
        facet_saving_a_result(
            client=get("client"),
            scorer=scorer,
            tournament=tournament,
            stage=get("stage"),
            match=match,
        )
