"""A run comment reaches the team's next judges only after the committee reviews it."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, can_dismiss, tournament_todo
from core.tests.factories import TeamFactory, TournamentFactory
from inspection.team_notes import confirmed_notes, pending_reviews
from rescue.inspection_gate import KIND
from rescue.models import RescueRun
from rescue.tests.views_helpers import _member, _simulation_run, _simulation_stage

pytestmark = pytest.mark.django_db


@pytest.fixture
def scored():
    stage = _simulation_stage(TournamentFactory(is_public=False))
    return _simulation_run(
        stage,
        team=TeamFactory(league=stage.league),
        status=RescueRun.Status.SCORED,
        comment="The robot lost a wheel on the ramp.",
    )


@pytest.fixture
def committee(client, scored):
    client.force_login(_member(scored.stage.league.tournament, TournamentMembership.Role.HOST))
    return client


def review_url(run):
    return reverse(
        "rescue:stage_run_note_review",
        kwargs={
            "slug": run.stage.league.tournament.slug,
            "abbrev": run.stage.league.abbrev,
            "pk": run.stage_id,
            "run_pk": run.pk,
        },
    )


def decision(run, choice="note", note="Check the wheels are fixed.", **extra):
    return {
        "version": run.version,
        f"{run.team_id}-decision": choice,
        f"{run.team_id}-note": note,
        **extra,
    }


def next_run(scored, **fields):
    return _simulation_run(
        scored.stage, team=scored.team, status=RescueRun.Status.PENDING, **fields
    )


def test_review_waits_for_the_teams_next_run(scored):
    tournament = scored.stage.league.tournament
    assert not pending_reviews(KIND, tournament)
    start = timezone.now() + timedelta(hours=1)
    next_run(scored, start_time=start)
    assert [run.next_start for run in pending_reviews(KIND, tournament)] == [start]
    staff = StaffSnapshot(everything=True)
    items = tournament_todo(TodoContext.load(tournament, staff=staff))[scored.stage.league]
    review = next(item for item in items if item.step == "run_note")
    assert review.due == start
    assert not can_dismiss(staff, review)


@pytest.mark.sweep
def test_review_stays_while_the_next_run_is_running(scored):
    start = timezone.now()
    _simulation_run(
        scored.stage, team=scored.team, status=RescueRun.Status.RUNNING, start_time=start
    )
    assert [run.next_start for run in pending_reviews(KIND, scored.stage.league.tournament)] == [
        start
    ]


@pytest.mark.sweep
def test_the_comment_is_the_starting_note(committee, scored):
    form = committee.get(review_url(scored)).context["decisions"][0]
    assert form.initial == {"note": scored.comment}


@pytest.mark.sweep
def test_next_judge_sees_the_confirmed_note(committee, scored):
    upcoming = next_run(scored)
    response = committee.post(review_url(scored), decision(scored, review_revision=""))
    assert response.status_code == 302
    assert [r.note for r in confirmed_notes(KIND, upcoming)] == ["Check the wheels are fixed."]
    assert not pending_reviews(KIND, scored.stage.league.tournament)

    scored.comment = "The robot lost both wheels."
    scored.save()
    assert not confirmed_notes(KIND, upcoming)


def test_nothing_from_the_run_shows_no_note(committee, scored):
    upcoming = next_run(scored)
    committee.post(review_url(scored), decision(scored, "none", "", review_revision=""))
    assert not confirmed_notes(KIND, upcoming)
    assert scored.note_reviews.get().note == ""


def test_a_long_comment_only_limits_a_kept_note(committee, scored):
    long = "The robot lost a wheel. " * 100
    run = _simulation_run(
        scored.stage,
        team=TeamFactory(league=scored.stage.league),
        status=RescueRun.Status.SCORED,
        comment=long,
    )

    response = committee.post(review_url(run), decision(run, "note", long, review_revision=""))
    assert response.status_code == 200
    assert "Keep the note to 2000 characters" in response.content.decode()
    assert not run.note_reviews.exists()

    response = committee.post(review_url(run), decision(run, "none", long, review_revision=""))
    assert response.status_code == 302
    assert run.note_reviews.get().note == ""


def test_stale_run_is_refused(committee, scored):
    stale = decision(scored, review_revision="")
    scored.comment = "Changed while the committee read it."
    scored.save()
    response = committee.post(review_url(scored), stale)
    assert response.status_code == 409
    assert "Nothing was saved." in response.content.decode()
    assert not scored.note_reviews.exists()
