"""Auto-place confirm page: preconditions, preview and the referee rule."""

from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.autoplace_views_helpers import _delete_matches, _drop_fields, _no_fit_match, _url
from core.tests.autoplace_views_helpers import draft_stage as draft_stage
from core.tests.autoplace_views_helpers import frozen_stage as frozen_stage
from core.tests.autoplace_views_helpers import ready_stage as ready_stage
from core.tests.factories import StageFactory, UserFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match, Referee, SoccerStageConfig
from soccer.schedule.report import UnplacedReason
from soccer.views.autoplace import _UNPLACED_REASON_LABELS, _unplaced_detail_text, build_plan
from tests.audit_guard import unlogged_writes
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
    def test_ready_stage_previews_the_placement(self, host_client, ready_stage):
        resp = host_client.get(_url(ready_stage))
        plan = resp.context["plan"]
        assert [p.label for p in plan.preconditions] == LABELS
        assert all(p.status == "ok" and p.fix_url is None for p in plan.preconditions)
        assert (plan.pending_match_count, plan.total_match_count) == (1, 1)
        assert (plan.field_window_count, plan.eligible_referee_count) == (1, 1)
        assert plan.field_window_hours == pytest.approx(3.0)
        assert plan.can_run
        assert plan.proposed_unplaced == []
        [row] = plan.proposed_placed
        assert row.match_code == Match.objects.get(stage=ready_stage).code
        assert row.field_name == "Field 1"
        assert (row.importance, row.importance_why) == ("0.20", "Round-robin match")
        assert Referee.objects.get().person.last_name in row.referee_names
        assert row.start_iso.startswith(f"{ready_stage.league.tournament.start_date}T")
        body = resp.content.decode()
        assert "1 window, 3.0 h total" in body
        assert "<th>Importance</th>" in body and "Round-robin match" in body
        assert "Will schedule — 1 match" in body
        assert f'action="{_url(ready_stage)}"' in body
        assert "disabled" not in body

    def test_unresolved_match_is_previewed_as_unplaced(self, host_client, ready_stage):
        placeholder = _no_fit_match(ready_stage, 2)
        resp = host_client.get(_url(ready_stage))
        plan = resp.context["plan"]
        assert plan.can_run
        assert plan.proposed_placed[0].match_code != placeholder.code
        [unplaced] = plan.proposed_unplaced
        assert (unplaced.match_code, unplaced.reason_label) == (
            placeholder.code,
            "No valid field + time slot",
        )
        assert "Won't schedule — 1 match" in resp.content.decode()

    def test_fix_links_render_for_missing_fields_and_referees(self, host_client, frozen_stage):
        body = host_client.get(_url(frozen_stage)).content.decode()
        slug = frozen_stage.league.tournament.slug
        assert reverse("tournament:referee_list", kwargs={"slug": slug}) in body
        assert "Add referees" in body
        assert "Add field hours" in body
        assert "disabled" in body

    def test_host_only_fix_links_become_hints_for_a_soccer_committee(
        self, client, host_client, frozen_stage
    ):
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


def _unfreeze(stage):
    with unlogged_writes("test data: unlock the team list the entries"):
        stage.entries.update(frozen_at=None)


def _disable_autoplace(stage):
    template = stage.league.tournament.schedule_template
    template.autoplace_enabled = False
    template.save()


def _break_timezone(stage):
    stage.league.tournament.timezone = "Not/A/Real/Zone"
    stage.league.tournament.save()


def _drop_referees(stage):
    Referee.objects.all().delete()


_GENERATE = ("tournament:stage_generate_fixtures_confirm", ("slug", "abbrev", "pk"))


@pytest.mark.parametrize(
    "label,breaker,fix,loops_back",
    [
        ("Team list locked", _unfreeze, _GENERATE, False),
        ("Stage has matches", _delete_matches, _GENERATE, False),
        (
            "Automatic scheduling enabled",
            _disable_autoplace,
            ("tournament:schedule_settings", ("slug",)),
            True,
        ),
        ("Timezone valid", _break_timezone, ("tournament:edit", ("slug",)), False),
        (
            "Field hours present",
            _drop_fields,
            ("tournament:locations", ("slug",)),
            False,
        ),
    ],
)
def test_failing_precondition_blocks_run_and_skips_preview(
    ready_stage, label, breaker, fix, loops_back
):
    breaker(ready_stage)
    plan = build_plan(ready_stage)
    [failing] = [p for p in plan.preconditions if p.status == "fail"]
    assert failing.label == label
    assert not plan.can_run
    assert plan.proposed_placed == plan.proposed_unplaced == []
    url_name, keys = fix
    scope = {
        "slug": ready_stage.league.tournament.slug,
        "abbrev": ready_stage.league.abbrev,
        "pk": ready_stage.pk,
    }
    assert failing.fix_url.startswith(reverse(url_name, kwargs={k: scope[k] for k in keys}))
    assert failing.fix_label
    # Only destinations that honour ``next`` get a round-trip back to this page.
    assert (f"next={quote(_url(ready_stage), safe='')}" in failing.fix_url) is loops_back


class TestRefereeRule:
    def test_confirm_page_shows_referees_per_match_with_change_link(self, host_client, ready_stage):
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

    def test_change_link_is_a_hint_without_settings_rights(self, client, frozen_stage):
        committee = UserFactory()
        give_permission(committee, frozen_stage.league.tournament, "soccer.committee")
        client.force_login(committee)
        body = client.get(_url(frozen_stage)).content.decode()
        assert "Ask an organizer to change it" in body
        assert "ask an organizer to schedule this stage without referees" in body
        resp = client.post(_url(frozen_stage), {"action": "without_referees"})
        assert resp.status_code == 403
        resp = client.post(_url(frozen_stage), {"action": "default_referees"})
        assert resp.status_code == 403
        assert frozen_stage.soccer_config.referees_per_match is None
        assert frozen_stage.league.tournament.schedule_template.referees_per_match == 1

    def test_failing_referee_check_offers_placing_without_referees(self, host_client, ready_stage):
        _drop_referees(ready_stage)
        body = host_client.get(_url(ready_stage)).content.decode()
        # No referee exists yet: one tournament-level hint, no warning on every match (W-26).
        assert "No referees have been added to this tournament yet" in body
        assert "will be understaffed" not in body
        # A warning, not a blocker: the matches are still placed, understaffed.
        plan = host_client.get(_url(ready_stage)).context["plan"]
        assert plan.can_run
        assert [
            p.status for p in plan.preconditions if p.label == "Referee availability present"
        ] == ["warn"]
        assert "Add referees</a>" in body
        assert 'name="action" value="without_referees"' in body
        assert "Schedule this stage without referees" in body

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

    def test_other_stages_keep_the_tournament_default(self, host_client, ready_stage, league):
        _drop_referees(ready_stage)
        host_client.post(_url(ready_stage), {"action": "without_referees"})
        other = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=other, rr_legs=1)
        assert build_plan(other).required_referee_count == 1
        assert build_plan(other).referee_count_source == "tournament"

    def test_stage_override_is_used_by_the_run(self, host_client, ready_stage):
        _drop_referees(ready_stage)
        host_client.post(_url(ready_stage), {"action": "without_referees"})
        host_client.post(_url(ready_stage))
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start is not None
        assert match.match_referees.count() == 0

    def test_use_the_tournament_default_clears_the_override(self, host_client, ready_stage):
        SoccerStageConfig.objects.filter(stage=ready_stage).update(referees_per_match=0)
        resp = host_client.post(_url(ready_stage), {"action": "default_referees"})
        assert resp.url == _url(ready_stage)
        assert SoccerStageConfig.objects.get(stage=ready_stage).referees_per_match is None
        assert build_plan(ready_stage).required_referee_count == 1

    def test_the_change_is_audit_logged(self, host_client, ready_stage):

        _drop_referees(ready_stage)
        host_client.post(_url(ready_stage), {"action": "without_referees"})
        entry = LogEntry.objects.get_for_object(ready_stage.soccer_config).latest("pk")
        assert entry.changes_dict["referees_per_match"] == ["None", "0"]
        assert entry.additional_data["tournament_id"] == ready_stage.league.tournament_id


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


def test_every_unplaced_reason_has_a_label():
    assert {member.value for member in UnplacedReason} <= set(_UNPLACED_REASON_LABELS)
