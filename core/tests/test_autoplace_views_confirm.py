"""Auto-place confirm page: preconditions, preview and the referee rule."""

import datetime
from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse

from core.tests.autoplace_views_helpers import _url
from core.tests.autoplace_views_helpers import draft_stage as draft_stage
from core.tests.autoplace_views_helpers import frozen_stage as frozen_stage
from core.tests.autoplace_views_helpers import ready_stage as ready_stage
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, UserFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match, Referee, SoccerStageConfig
from soccer.schedule.report import UnplacedReason
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.views.autoplace import _unplaced_detail_text, build_plan
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


LABELS = [
    "Team list locked",
    "Stage has matches",
    "Schedule template configured",
    "Automatic scheduling enabled",
    "Timezone valid",
    "Field hours present",
    "Referee availability present",
]


class TestConfirmPage:
    def test_fix_links_render_and_become_hints_for_a_soccer_committee(
        self, client, host_client, frozen_stage
    ):
        body = host_client.get(_url(frozen_stage)).content.decode()
        slug = frozen_stage.league.tournament.slug
        assert reverse("tournament:referee_list", kwargs={"slug": slug}) in body
        assert "Add referees" in body
        assert "Add field hours" in body
        assert "disabled" in body

        _break_timezone(frozen_stage)
        tournament = frozen_stage.league.tournament
        committee = UserFactory()
        give_permission(committee, tournament, "soccer.committee")
        edit_url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
        fields_url = reverse("tournament:locations", kwargs={"slug": tournament.slug})
        fields_url += "?sport=soccer"

        host_body = host_client.get(_url(frozen_stage)).content.decode()
        client.force_login(committee)
        response = client.get(_url(frozen_stage))
        body = response.content.decode()

        assert response.status_code == 200
        assert edit_url in host_body and fields_url in host_body
        # The fix link is a hint for the committee (its sidebar still links Fields & rooms).
        assert edit_url not in body and f'href="{fields_url}">Add field hours' not in body
        assert "Ask an organizer to edit tournament settings." in body
        assert "Ask an organizer to add field hours." in body
        # The committee manages referees itself, so that fix stays a link.
        assert "Add referees</a>" in body


def test_a_league_that_no_field_lists_is_named_with_a_link_to_a_field(frozen_stage, tournament):
    """#942: the fields have hours but list another league, so the fix is on a field's card."""
    other = LeagueFactory(tournament=tournament, league_type=frozen_stage.league.league_type)
    field = FieldFactory(tournament=tournament, name="Field 1")
    field.leagues.add(other)
    FieldAvailabilityFactory(
        field=field,
        date=tournament.start_date,
        starts_at=datetime.time(9, 0),
        ends_at=datetime.time(12, 0),
    )

    row = _field_hours_row(frozen_stage)

    assert row.status == "fail"
    assert f"No field lists {frozen_stage.league.abbrev}" in row.detail
    assert row.fix_url.endswith(f"?sport=soccer&location={field.pk}")

    # Once a field lists the league, its hours count.
    field.leagues.add(frozen_stage.league)
    assert _field_hours_row(frozen_stage).status == "ok"


def _field_hours_row(stage):
    return next(p for p in build_plan(stage).preconditions if p.label == "Field hours present")


def _break_timezone(stage):
    stage.league.tournament.timezone = "Not/A/Real/Zone"
    stage.league.tournament.save()


def _drop_referees(stage):
    Referee.objects.all().delete()


_GENERATE = ("tournament:stage_generate_fixtures_confirm", ("slug", "abbrev", "pk"))


class TestRefereeRule:
    def test_the_referee_rule_from_a_green_check_to_a_stage_override_and_back(
        self, client_for, ready_stage, league
    ):
        host_client, client = client_for("host"), Client()
        body = host_client.get(_url(ready_stage)).content.decode()
        settings = reverse(
            "tournament:schedule_settings", kwargs={"slug": ready_stage.league.tournament.slug}
        )
        assert "Referees per match: <strong>1</strong>" in body
        assert "the tournament default" in body
        assert (
            f'href="{settings}?next={quote(_url(ready_stage), safe="")}">'
            "Change the tournament default</a>" in body
        )
        # The precondition is green, so there's no "place without referees" offer.
        assert "Schedule this stage without referees" not in body
        assert "Use the tournament default" not in body

        _drop_referees(ready_stage)
        page = host_client.get(_url(ready_stage))
        body = page.content.decode()
        # No referee exists yet: one tournament-level hint, no warning on every match (W-26).
        assert "No referees have been added to this tournament yet" in body
        assert "will be understaffed" not in body
        # A warning, not a blocker: the matches are still placed, understaffed.
        plan = page.context["plan"]
        assert plan.can_run
        assert [
            p.status for p in plan.preconditions if p.label == "Referee availability present"
        ] == ["warn"]
        assert "Add referees</a>" in body
        assert 'name="action" value="without_referees"' in body
        assert "Schedule this stage without referees" in body

        # Without settings rights the change link is a hint, and the posts are refused.
        committee = UserFactory()
        give_permission(committee, ready_stage.league.tournament, "soccer.committee")
        client.force_login(committee)
        body = client.get(_url(ready_stage)).content.decode()
        assert "Ask an organizer to change it" in body
        assert "ask an organizer to schedule this stage without referees" in body
        for action in ("without_referees", "default_referees"):
            assert client.post(_url(ready_stage), {"action": action}).status_code == 403
        assert ready_stage.soccer_config.referees_per_match is None
        assert ready_stage.league.tournament.schedule_template.referees_per_match == 1

        resp = host_client.post(_url(ready_stage), {"action": "without_referees"})
        assert resp.url == _url(ready_stage)
        # The override is on the stage; the tournament-wide setting is untouched.
        config = SoccerStageConfig.objects.get(stage=ready_stage)
        assert config.referees_per_match == 0
        template = ready_stage.league.tournament.schedule_template
        template.refresh_from_db()
        assert template.referees_per_match == 1
        assert Match.objects.get(stage=ready_stage).scheduled_start is None  # preview first
        page = host_client.get(resp.url)
        plan = page.context["plan"]
        assert plan.can_run and plan.proposed_placed[0].referee_names == ""
        assert (plan.required_referee_count, plan.referee_count_source) == (0, "stage")
        body = page.content.decode()
        assert "set for this stage only (the tournament default is 1)" in body
        assert "Use the tournament default" in body
        assert "Change the tournament default" in body
        # The change is audit logged.
        entry = LogEntry.objects.get_for_object(ready_stage.soccer_config).latest("pk")
        assert entry.changes_dict["referees_per_match"] == ["None", "0"]
        assert entry.additional_data["tournament_id"] == ready_stage.league.tournament_id
        # Other stages keep the tournament default.
        other = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=other, rr_legs=1)
        assert build_plan(other).required_referee_count == 1
        assert build_plan(other).referee_count_source == "tournament"
        # "Use the tournament default" clears the override.
        resp = host_client.post(_url(ready_stage), {"action": "default_referees"})
        assert resp.url == _url(ready_stage)
        assert SoccerStageConfig.objects.get(stage=ready_stage).referees_per_match is None
        assert build_plan(ready_stage).required_referee_count == 1
        # The stage override is used by the run.
        host_client.post(_url(ready_stage), {"action": "without_referees"})
        host_client.post(_url(ready_stage))
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start is not None
        assert match.match_referees.count() == 0


def test_insufficient_referee_detail_names_field_and_slot():
    detail = {
        "available": 0,
        "required": 1,
        "attempted_start_iso": "2026-04-25T14:00:00+02:00",
        "attempted_field_name": "Field 1",
    }
    reason = UnplacedReason.INSUFFICIENT_REFEREES.value
    assert _unplaced_detail_text(reason, detail) == "0 of 1 needed at Field 1 · 2026-04-25 14:00"
    assert _unplaced_detail_text(UnplacedReason.NO_VALID_SLOT.value, detail) == ""
