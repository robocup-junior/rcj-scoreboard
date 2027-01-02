"""An open Conditional blocks that robot before kick-off (#380): the block, confirm and clear."""

import datetime as dt
import json
from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse

from core import archive
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import Inspection
from inspection.service import tournament_today
from inspection.tests.factories import (
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.facets import facet

pytestmark = pytest.mark.django_db

COND = Inspection.Result.CONDITIONAL


@pytest.fixture
def setup(stage):
    """A scheduled match; both teams field two robots."""
    LeagueInspectionFactory(league=stage.league, robots_per_team=2)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Alpha"),
        away_team=TeamFactory(league=stage.league, name="Beta"),
    )
    today = tournament_today(stage.league.tournament)
    for team in (match.home_team, match.away_team):
        for number in (1, 2):
            # Every robot passed today, so only what a test adds can block.
            InspectionFactory(robot=RobotFactory(team=team, number=number), inspection_date=today)
    return match


def conditional(team, number=1, texts=("Tape the handle",), day=None):
    robot = team.robots.get(number=number)
    robot.inspections.all().delete()
    day = day or tournament_today(team.league.tournament)
    inspection = InspectionFactory(robot=robot, inspection_date=day, result=COND)
    return inspection, [
        inspection.conditions.create(text=text, position=i) for i, text in enumerate(texts)
    ]


class TestPayloadAndApi:
    def detail(self, client, match):
        _t, raw, _ = mint_scorer_token(match)
        resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
        return resp.json()

    def facet_payload_lists_conditions_and_blocked(self, client, setup):
        _, (cond,) = conditional(setup.home_team, 1)
        body = self.detail(client, setup)
        assert body["home_inspection_conditions"] == [
            {"id": cond.pk, "robot": 1, "text": "Tape the handle", "met": False}
        ]
        assert body["away_inspection_conditions"] == []
        assert body["blocked"] is False and "robot 1" in body["block_message"]
        conditional(setup.home_team, 2)
        assert self.detail(client, setup)["blocked"] is True

    def post_conditions(self, client, raw, ids):
        return client.post(
            reverse("soccer_api:match_conditions"),
            data=json.dumps({"conditions": ids}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )

    def facet_confirm_partly_then_fully_clears(self, client, setup):
        inspection, (a, b) = conditional(setup.home_team, 1, ("A", "B"))
        token, raw, _ = mint_scorer_token(setup)
        resp = self.post_conditions(client, raw, [a.pk])
        assert resp.status_code == 200 and resp.json()["confirmed"] == 1
        inspection.refresh_from_db()
        assert inspection.is_open_conditional
        a.refresh_from_db()
        assert (a.met_via, a.met_occasion, a.met_by_id) == (
            "app",
            KIND.key(setup),
            token.created_by_id,
        )
        resp = self.post_conditions(client, raw, [a.pk, b.pk])
        assert resp.json()["confirmed"] == 1 and resp.json()["blocked"] is False
        inspection.refresh_from_db()
        assert inspection.cleared_how == "conditions_met" and not inspection.is_open_conditional
        assert not token.__class__.objects.get(pk=token.pk).consumed_at  # not used up

    def facet_a_third_teams_condition_cannot_be_confirmed(self, client, setup):
        other = TeamFactory(league=setup.stage.league)
        RobotFactory(team=other, number=1)
        _, (cond,) = conditional(other, 1)
        _t, raw, _ = mint_scorer_token(setup)
        assert self.post_conditions(client, raw, [cond.pk]).json()["confirmed"] == 0
        cond.refresh_from_db()
        assert cond.met_at is None

    def facet_bad_token_body_and_archive(self, client, setup):
        _t, raw, _ = mint_scorer_token(setup)
        assert self.post_conditions(client, "x.y", []).status_code == 401
        assert (
            client.post(
                reverse("soccer_api:match_conditions"),
                data="{}",
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {raw}",
            ).status_code
            == 422
        )
        tournament = setup.stage.league.tournament
        tournament.is_archived = True
        tournament.save()
        assert self.post_conditions(client, raw, []).status_code == 423

    def facet_revoked_token_gets_401(self, client, setup):
        token, raw, _ = mint_scorer_token(setup)
        token.revoked_at = dt.datetime.now(dt.UTC)
        token.save()
        assert self.post_conditions(client, raw, []).status_code == 401

    def facet_confirmation_audit_carries_via_token(self, client, setup):
        _, (cond,) = conditional(setup.home_team)
        _t, raw, _ = mint_scorer_token(setup)
        self.post_conditions(client, raw, [cond.pk])
        entry = LogEntry.objects.filter(
            object_pk=str(cond.pk), action=LogEntry.Action.UPDATE
        ).first()
        assert entry is not None and "via_token" in json.dumps(entry.additional_data)

    def facet_result_is_accepted_with_a_warning(self, client, setup):
        conditional(setup.home_team)
        _t, raw, _ = mint_scorer_token(setup)
        resp = client.post(
            reverse("soccer_api:match_result"),
            data=json.dumps(
                {
                    "home_goals": 1,
                    "away_goals": 0,
                    "version": setup.version,
                    "idempotency_key": "k1",
                    "comment": "",
                }
            ),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        assert resp.status_code == 200, resp.content
        assert "robot 1" in resp.json()["inspection_warning"]
        setup.refresh_from_db()
        assert setup.status == Match.Status.COMPLETED

    @pytest.mark.django_db
    def test_scenarios(self, request, setup):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, setup) as get:  # payload_lists_conditions_and_blocked
            self.facet_payload_lists_conditions_and_blocked(client=get("client"), setup=setup)
        with facet(request, setup) as get:  # confirm_partly_then_fully_clears
            self.facet_confirm_partly_then_fully_clears(client=get("client"), setup=setup)
        with facet(request, setup) as get:  # a_third_teams_condition_cannot_be_confirmed
            self.facet_a_third_teams_condition_cannot_be_confirmed(
                client=get("client"), setup=setup
            )
        with facet(request, setup) as get:  # bad_token_body_and_archive
            self.facet_bad_token_body_and_archive(client=get("client"), setup=setup)
        with facet(request, setup) as get:  # revoked_token_gets_401
            self.facet_revoked_token_gets_401(client=get("client"), setup=setup)
        with facet(request, setup) as get:  # confirmation_audit_carries_via_token
            self.facet_confirmation_audit_carries_via_token(client=get("client"), setup=setup)
        with facet(request, setup) as get:  # result_is_accepted_with_a_warning
            self.facet_result_is_accepted_with_a_warning(client=get("client"), setup=setup)


def edit_url(match, name="soccer:match_edit", **kw):
    return reverse(
        name, kwargs={"slug": match.stage.league.tournament.slug, "number": match.number, **kw}
    )


class TestMatchPage:
    def facet_panel_confirm_and_partial(self, scorer_client, setup):
        inspection, (a, b) = conditional(setup.home_team, 1, ("A", "B"))
        page = scorer_client.get(edit_url(setup)).content.decode()
        assert "Before kick-off" in page and "Robot 1 may not play" in page
        assert "Clear</button>" in page  # the results desk (committee) holds the override
        referee = Client()
        setup.scheduled_start = dt.datetime.now(dt.UTC)
        setup.save()
        user = UserFactory()
        MatchRefereeFactory(
            match=setup,
            referee=RefereeFactory(tournament=setup.stage.league.tournament, person__user=user),
        )
        referee.force_login(user)
        assert "Clear</button>" not in referee.get(edit_url(setup)).content.decode()
        resp = scorer_client.post(
            edit_url(setup, "soccer:match_inspection_confirm"), {"condition": [a.pk]}
        )
        assert resp.status_code == 302
        a.refresh_from_db()
        assert (a.met_via, a.met_occasion) == ("web", KIND.key(setup))
        inspection.refresh_from_db()
        assert inspection.is_open_conditional
        scorer_client.post(
            edit_url(setup, "soccer:match_inspection_confirm"), {"condition": [b.pk]}
        )
        inspection.refresh_from_db()
        assert inspection.cleared_how == "conditions_met"
        assert "Before kick-off" not in scorer_client.get(edit_url(setup)).content.decode()

    def facet_a_non_ascii_digit_is_ignored_not_a_500(self, scorer_client, setup):
        conditional(setup.home_team)
        resp = scorer_client.post(
            edit_url(setup, "soccer:match_inspection_confirm"), {"condition": ["\u00b2"]}
        )
        assert resp.status_code == 302

    def facet_confirming_runs_under_the_tournament_lock(self, scorer_client, setup):
        _, (a,) = conditional(setup.home_team)
        with mock.patch("core.mixins.lock_tournament", wraps=archive.lock_tournament) as lock:
            scorer_client.post(
                edit_url(setup, "soccer:match_inspection_confirm"), {"condition": [a.pk]}
            )
        lock.assert_called_once_with(setup.stage.league.tournament.pk)

    def facet_no_panel_without_open_conditions(self, scorer_client, setup):
        assert "Before kick-off" not in scorer_client.get(edit_url(setup)).content.decode()

    def facet_confirm_needs_the_match_role(self, client, setup):
        _, (a,) = conditional(setup.home_team)
        client.force_login(UserFactory())
        resp = client.post(
            edit_url(setup, "soccer:match_inspection_confirm"), {"condition": [a.pk]}
        )
        assert resp.status_code in (403, 404)
        a.refresh_from_db()
        assert a.met_at is None

    def facet_a_score_is_saved_with_a_warning(self, scorer_client, setup):
        conditional(setup.home_team, 1)
        conditional(setup.home_team, 2)
        resp = scorer_client.post(
            edit_url(setup),
            {
                "version": setup.version,
                "status": "completed",
                "home_goals": 2,
                "away_goals": 1,
                "forfeit_side": "",
                "comment": "",
            },
            follow=True,
        )
        setup.refresh_from_db()
        assert setup.status == Match.Status.COMPLETED
        # The match is over (#949): the message says what was missing, not "cannot play".
        assert [str(m) for m in resp.context["messages"]][1] == (
            "Inspection: Alpha played without a robot cleared to play: robot 1 had open"
            " conditions; robot 2 had open conditions. The result is saved as entered."
        )

    @pytest.mark.django_db
    def test_scenarios(self, request, setup):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, setup) as get:  # panel_confirm_and_partial
            self.facet_panel_confirm_and_partial(scorer_client=get("scorer_client"), setup=setup)
        with facet(request, setup) as get:  # a_non_ascii_digit_is_ignored_not_a_500
            self.facet_a_non_ascii_digit_is_ignored_not_a_500(
                scorer_client=get("scorer_client"), setup=setup
            )
        with facet(request, setup) as get:  # confirming_runs_under_the_tournament_lock
            self.facet_confirming_runs_under_the_tournament_lock(
                scorer_client=get("scorer_client"), setup=setup
            )
        with facet(request, setup) as get:  # no_panel_without_open_conditions
            self.facet_no_panel_without_open_conditions(
                scorer_client=get("scorer_client"), setup=setup
            )
        with facet(request, setup) as get:  # confirm_needs_the_match_role
            self.facet_confirm_needs_the_match_role(client=get("client"), setup=setup)
        with facet(request, setup) as get:  # a_score_is_saved_with_a_warning
            self.facet_a_score_is_saved_with_a_warning(
                scorer_client=get("scorer_client"), setup=setup
            )


class TestResultsEntry:
    def test_row_marker_and_json_warning(self, scorer_client, setup):
        conditional(setup.home_team, 1)
        url = reverse("soccer:results_entry", kwargs={"slug": setup.stage.league.tournament.slug})
        page = scorer_client.get(url).content.decode()
        assert "Robot 1 blocked" in page
        conditional(setup.home_team, 2)
        assert "Blocked: confirm conditions" in scorer_client.get(url).content.decode()
        resp = scorer_client.post(
            edit_url(setup, "soccer:match_result_json"),
            data=json.dumps({"home_goals": 1, "away_goals": 0, "version": setup.version}),
            content_type="application/json",
        )
        assert resp.status_code == 200 and "inspection_warning" in resp.json()
