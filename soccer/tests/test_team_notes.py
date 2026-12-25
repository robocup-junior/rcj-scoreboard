"""A result comment reaches other referees only after an explicit team decision."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, can_dismiss, tournament_todo
from inspection.service import tournament_today
from inspection.team_notes import confirmed_notes, pending_reviews
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory
from soccer.inspection_gate import KIND
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory, report_match


def result(stage):
    return report_match(MatchFactory(stage=stage), 2, 1, comment="Home bumper caught the carpet.")


def match_url(name, match):
    return reverse(
        f"soccer:{name}",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
    )


def decision(match, home="none", note="", away="none"):
    return {
        "version": match.version,
        f"{match.home_team_id}-decision": home,
        f"{match.home_team_id}-note": note,
        f"{match.away_team_id}-decision": away,
    }


def _review_follows_the_draw(result, tournament, stage):
    assert not pending_reviews(KIND, tournament)
    MatchFactory(stage=stage, home_team=result.away_team)
    assert pending_reviews(KIND, tournament)[0].next_start is None
    kickoff = timezone.now() + timedelta(hours=1)
    MatchFactory(stage=stage, away_team=result.home_team, scheduled_start=kickoff)
    staff = StaffSnapshot(everything=True)
    items = tournament_todo(TodoContext.load(tournament, staff=staff))[stage.league]
    review = next(item for item in items if item.step == "match_note")
    assert review.due == kickoff
    assert not can_dismiss(staff, review)


def _assigned_referee_sees_only_the_selected_teams_note(
    host_client, result, public_tournament, stage, user, client
):
    note = "Check that the bumper clears the carpet."
    host_client.post(match_url("match_note_review", result), decision(result, "note", note))
    upcoming = MatchFactory(
        stage=stage, away_team=result.home_team, scheduled_start=timezone.now() + timedelta(hours=1)
    )
    referee = RefereeFactory(tournament=public_tournament, person__user=user)
    MatchRefereeFactory(match=upcoming, referee=referee)
    client.force_login(user)
    page = client.get(match_url("match_edit", upcoming)).content.decode()
    assert note in page and result.comment not in page
    assert not confirmed_notes(KIND, MatchFactory(stage=stage, home_team=result.away_team))
    client.logout()
    public = client.get(reverse("soccer:next_matches", kwargs={"slug": public_tournament.slug}))
    assert upcoming.home_team.name in public.content.decode()
    assert note not in public.content.decode()


def _revising_a_decision_can_clear_a_note(host_client, result, stage):
    upcoming = MatchFactory(stage=stage, home_team=result.home_team)
    url = match_url("match_note_review", result)
    host_client.post(url, decision(result, "note", "Check bumper"))
    page = host_client.get(url)
    host_client.post(url, decision(result) | {"review_revision": page.context["review_revision"]})
    assert not confirmed_notes(KIND, upcoming)
    assert result.note_reviews.count() == 2


def _stale_review_cannot_clear_another_managers_warning(host_client, result):
    url = match_url("match_note_review", result)
    stale = decision(result, away="note") | {f"{result.away_team_id}-note": "Check wheels"}
    stale["review_revision"] = host_client.get(url).context["review_revision"]
    host_client.post(url, decision(result, "note", "Check bumper"))

    response = host_client.post(url, stale)
    assert response.status_code == 409
    page = response.content.decode()
    assert "Check wheels" in page and "Check bumper" in page
    assert f'href="{url}"' in page
    assert 'name="review_revision"' not in page
    assert result.note_reviews.get(team=result.home_team).note == "Check bumper"


def _committee_can_turn_a_dashboard_task_into_a_team_note(
    client, scorer, result, tournament, stage
):
    client.force_login(scorer)  # every variant shares one client
    upcoming = MatchFactory(stage=stage, away_team=result.home_team)
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    url = match_url("match_note_review", result)
    assert f'href="{url}"' in client.get(dashboard).content.decode()
    client.post(url, decision(result, "note", "Check bumper"))
    assert confirmed_notes(KIND, upcoming).get().note == "Check bumper"
    assert f'href="{url}"' not in client.get(dashboard).content.decode()


def _removed_comment_keeps_the_unsaved_draft(host_client, result):
    url = match_url("match_note_review", result)
    stale = decision(result, "note", "Check bumper")
    result.comment = ""
    result.save()
    response = host_client.post(url, stale)
    assert response.status_code == 409
    assert "Check bumper" in response.content.decode()
    assert not result.note_reviews.exists()


def _corrected_comment_needs_review_again(host_client, result, tournament, stage):
    upcoming = MatchFactory(stage=stage, home_team=result.home_team)
    url = match_url("match_note_review", result)
    data = decision(result, "note", "Check bumper")
    host_client.post(url, data)
    assert not pending_reviews(KIND, tournament)
    result.comment = "Correction. It was the away team."
    result.save()
    assert host_client.post(url, data).status_code == 409
    assert pending_reviews(KIND, tournament) == [result]
    assert not confirmed_notes(KIND, upcoming)


def _both_decisions_required(host_client, result, data):
    host_client.post(match_url("match_note_review", result), decision(result, **data))
    assert not result.note_reviews.exists()


def _only_link_an_open_condition_of_the_selected_team(
    host_client, result, league, tournament, gone
):
    LeagueInspectionFactory(league=league)
    MatchFactory(
        stage=result.stage,
        home_team=result.away_team,
        away_team=result.home_team,
        scheduled_start=timezone.now() + timedelta(hours=1),
    )
    inspection = InspectionFactory(
        robot__team=result.home_team,
        robot__number=1,
        inspection_date=tournament_today(tournament),
        result="conditional",
    )
    condition = inspection.conditions.create(text="Secure bumper")
    url = match_url("match_note_review", result)
    host_client.post(url, decision(result, away=condition.pk))
    assert not result.note_reviews.exists()
    host_client.post(url, decision(result, home=condition.pk))
    assert result.note_reviews.get(team=result.home_team).condition == condition
    if gone == "deleted":
        condition.delete()
    else:  # a re-save of the record keeps the condition, marked replaced
        condition.replaced_at = timezone.now()
        condition.save(update_fields=["replaced_at"])
    assert pending_reviews(KIND, tournament) == [result]


def _cannot_link_checks_the_next_referee_will_not_see(
    reason, result, stage, league, tournament, host_client
):
    LeagueInspectionFactory(
        league=league, mode="every_game", on_missing="ignore" if reason == "ignored" else "block"
    )
    now = timezone.now()
    upcoming = MatchFactory(
        stage=stage, home_team=result.home_team, scheduled_start=now + timedelta(minutes=10)
    )
    if reason == "later_game":
        upcoming = MatchFactory(
            stage=stage, home_team=result.home_team, scheduled_start=now + timedelta(hours=2)
        )
    inspection = InspectionFactory(
        robot__team=result.home_team,
        robot__number=1,
        occasion=f"match:{upcoming.pk}",
        inspection_date=tournament_today(tournament),
        result="conditional",
    )
    condition = inspection.conditions.create(text="Check the wheel")
    response = host_client.post(
        match_url("match_note_review", result), decision(result, home=condition.pk)
    )
    assert response.status_code == 409
    assert response.context["drafts"][0]["decision"] == str(condition.pk)
    assert not result.note_reviews.exists()


def _the_marked_teams_note_starts_from_the_comment(host_client, stage):
    match = report_match(
        MatchFactory(stage=stage), 1, 0, comment="Loose bumper", comment_about_away=True
    )
    home, away = host_client.get(match_url("match_note_review", match)).context["decisions"]
    assert (home.initial, away.initial) == ({}, {"note": "Loose bumper"})


def test_team_notes(
    tournament, stage, host_client, public_tournament, user, client, scorer, league, host
):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _the_marked_teams_note_starts_from_the_comment,
            Group(
                "result",
                [
                    _review_follows_the_draw,
                    _assigned_referee_sees_only_the_selected_teams_note,
                    _revising_a_decision_can_clear_a_note,
                    _stale_review_cannot_clear_another_managers_warning,
                    _committee_can_turn_a_dashboard_task_into_a_team_note,
                    _removed_comment_keeps_the_unsaved_draft,
                    _corrected_comment_needs_review_again,
                    (_both_decisions_required, {"data": {"away": ""}}),
                    (_both_decisions_required, {"data": {"home": "note", "note": " "}}),
                    (_only_link_an_open_condition_of_the_selected_team, {"gone": "deleted"}),
                    (_only_link_an_open_condition_of_the_selected_team, {"gone": "replaced"}),
                    (_cannot_link_checks_the_next_referee_will_not_see, {"reason": "later_game"}),
                    (_cannot_link_checks_the_next_referee_will_not_see, {"reason": "ignored"}),
                ],
            ),
        ],
        tournament=tournament,
        stage=stage,
        host_client=host_client,
        host=host,
        public_tournament=public_tournament,
        user=user,
        client=client,
        scorer=scorer,
        league=league,
        lazy={"result": result},
    )
