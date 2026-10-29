import datetime
import zoneinfo
from urllib.parse import quote

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import (
    FieldFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match, Referee, SoccerStageConfig
from soccer.scheduling import UnplacedReason
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from soccer.views.autoplace import _UNPLACED_REASON_LABELS, _unplaced_detail_text, build_plan
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

LABELS = [
    "Stage frozen",
    "Stage has matches",
    "Schedule template configured",
    "Auto-placement enabled",
    "Timezone valid",
    "Field availability present",
    "Referee availability present",
]


def _frozen_at():
    # ``entered_at`` is auto_now_add; a future freeze keeps the gte-entered CHECK deterministic.
    return datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5)


def _unplaced_match(stage, sequence, home=None, away=None):
    return MatchFactory(
        stage=stage,
        sequence=sequence,
        home_team=home,
        away_team=away,
        scheduled_start=None,
        field=None,
        duration=datetime.timedelta(minutes=25),
    )


@pytest.fixture
def draft_stage(league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    return stage


@pytest.fixture
def frozen_stage(draft_stage, league):
    """Frozen entries and one unplaced match, but no fields or referees."""
    teams = [TeamFactory(league=league) for _ in range(2)]
    for team in teams:
        StageEntryFactory(stage=draft_stage, team=team, frozen_at=_frozen_at())
    _unplaced_match(draft_stage, 1, *teams)
    return draft_stage


@pytest.fixture
def ready_stage(frozen_stage, tournament, league):
    """``frozen_stage`` plus a 09:00-12:00 field window and one available referee."""
    field = FieldFactory(tournament=tournament, name="Field 1")
    FieldAvailabilityFactory(
        field=field,
        date=tournament.start_date,
        starts_at=datetime.time(9, 0),
        ends_at=datetime.time(12, 0),
    )
    ref = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    day_start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=day_start - datetime.timedelta(hours=1),
        ends_at=day_start + datetime.timedelta(hours=5),
    )
    return frozen_stage


def _url(stage, name="tournament:stage_autoplace_confirm"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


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
        assert Referee.objects.get().last_name in row.referee_names
        assert row.start_iso.startswith(f"{ready_stage.league.tournament.start_date}T")
        body = resp.content.decode()
        assert "1 window, 3.0 h total" in body
        assert "Will place — 1 match" in body
        assert f'action="{_url(ready_stage)}"' in body
        assert "disabled" not in body

    def test_unresolved_match_is_previewed_as_unplaced(self, host_client, ready_stage):
        placeholder = _unplaced_match(ready_stage, 2)
        resp = host_client.get(_url(ready_stage))
        plan = resp.context["plan"]
        assert plan.can_run
        assert plan.proposed_placed[0].match_code != placeholder.code
        [unplaced] = plan.proposed_unplaced
        assert (unplaced.match_code, unplaced.reason_label) == (
            placeholder.code,
            "Teams not yet resolved",
        )
        assert "Won't place — 1 match" in resp.content.decode()

    def test_fix_links_render_for_missing_fields_and_referees(self, host_client, frozen_stage):
        body = host_client.get(_url(frozen_stage)).content.decode()
        slug = frozen_stage.league.tournament.slug
        assert reverse("tournament:referee_list", kwargs={"slug": slug}) in body
        assert "Add referees" in body
        assert "Add field availability" in body
        assert "disabled" in body

    def test_host_only_fix_links_become_hints_for_a_soccer_committee(
        self, client, host_client, frozen_stage
    ):
        _break_timezone(frozen_stage)
        tournament = frozen_stage.league.tournament
        committee = UserFactory()
        StaffGrant.objects.create(user=committee, tournament=tournament, role="soccer.committee")
        edit_url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
        fields_url = reverse(
            "tournament:field_list",
            kwargs={"slug": tournament.slug, "abbrev": frozen_stage.league.abbrev},
        )

        host_body = host_client.get(_url(frozen_stage)).content.decode()
        client.force_login(committee)
        response = client.get(_url(frozen_stage))
        body = response.content.decode()

        assert response.status_code == 200
        assert edit_url in host_body and fields_url in host_body
        assert edit_url not in body and fields_url not in body
        assert "Ask a host to edit tournament settings." in body
        assert "Ask a host to add field availability." in body
        # The committee manages referees itself, so that fix stays a link.
        assert "Add referees →" in body


def _unfreeze(stage):
    with unlogged_writes("test data: unfreeze the entries"):
        stage.entries.update(frozen_at=None)


def _delete_matches(stage):
    Match.objects.filter(stage=stage).delete()


def _disable_autoplace(stage):
    template = stage.league.tournament.schedule_template
    template.autoplace_enabled = False
    template.save()


def _break_timezone(stage):
    stage.league.tournament.timezone = "Not/A/Real/Zone"
    stage.league.tournament.save()


def _drop_fields(stage):
    stage.league.tournament.fields.all().delete()


def _drop_referees(stage):
    Referee.objects.all().delete()


_GENERATE = ("tournament:stage_generate_fixtures_confirm", ("slug", "abbrev", "pk"))


@pytest.mark.parametrize(
    "label,breaker,fix,loops_back",
    [
        ("Stage frozen", _unfreeze, _GENERATE, False),
        ("Stage has matches", _delete_matches, _GENERATE, False),
        (
            "Auto-placement enabled",
            _disable_autoplace,
            ("tournament:schedule_settings", ("slug",)),
            True,
        ),
        ("Timezone valid", _break_timezone, ("tournament:edit", ("slug",)), False),
        (
            "Field availability present",
            _drop_fields,
            ("tournament:field_list", ("slug", "abbrev")),
            True,
        ),
        (
            "Referee availability present",
            _drop_referees,
            ("tournament:referee_list", ("slug",)),
            True,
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


class TestPost:
    def test_places_stashes_report_and_redirects(self, host_client, ready_stage):
        resp = host_client.post(_url(ready_stage))
        assert resp.url == _url(ready_stage, "tournament:stage_autoplace_report")
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start is not None and match.field is not None
        assert host_client.session[f"autoplace_report_{ready_stage.pk}"] == {
            "placed_count": 1,
            "unplaced": [],
        }
        [flash] = get_messages(resp.wsgi_request)
        assert (flash.level_tag, str(flash)) == ("success", "Auto-placed 1 match.")

    def test_partial_run_warns_and_stashes_labels(self, host_client, ready_stage):
        placeholder = _unplaced_match(ready_stage, 2)
        resp = host_client.post(_url(ready_stage))
        [flash] = get_messages(resp.wsgi_request)
        assert flash.level_tag == "warning"
        assert str(flash) == "Auto-placed 1 match; 1 couldn't be placed."
        [row] = host_client.session[f"autoplace_report_{ready_stage.pk}"]["unplaced"]
        assert row["match_code"] == placeholder.code
        assert row["reason"] == "teams_not_resolved"
        assert row["reason_label"] == "Teams not yet resolved"

    def test_value_error_rerenders_confirm(self, host_client, ready_stage, monkeypatch):
        def boom(*args, **kwargs):
            raise ValueError("boom")

        monkeypatch.setattr("soccer.views.autoplace.autoplace_stage", boom)
        resp = host_client.post(_url(ready_stage))
        assert resp.status_code == 200
        assert b"Auto-place failed." in resp.content
        assert b"boom" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None


class TestReport:
    def test_empty_without_a_stashed_report(self, host_client, frozen_stage):
        resp = host_client.get(_url(frozen_stage, "tournament:stage_autoplace_report"))
        assert resp.context["report"] is None
        assert b"No report yet" in resp.content

    def test_renders_stashed_report_once(self, host_client, frozen_stage):
        session = host_client.session
        session[f"autoplace_report_{frozen_stage.pk}"] = {
            "placed_count": 3,
            "unplaced": [
                {
                    "match_code": "F1",
                    "reason": "no_valid_slot",
                    "reason_label": "No valid field + time slot",
                    "detail_text": "",
                    "detail": {},
                },
                {
                    "match_code": "SF1",
                    "reason": "insufficient_referees",
                    "reason_label": "Not enough eligible referees",
                    "detail_text": "0 of 1 needed at Field 1 · 2026-04-25 14:00",
                    "detail": {},
                },
            ],
        }
        session.save()
        url = _url(frozen_stage, "tournament:stage_autoplace_report")
        resp = host_client.get(url)
        assert resp.context["report"].placed_count == 3
        body = resp.content.decode()
        for text in ("F1", "SF1", "No valid field + time slot", "0 of 1 needed at Field 1"):
            assert text in body
        assert b"No report yet" in host_client.get(url).content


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


class TestEntryListCta:
    def _body(self, client, stage):
        return client.get(_url(stage, "tournament:entry_list")).content

    def test_shown_to_host_once_frozen_with_matches(self, host_client, frozen_stage):
        assert b"Auto-place schedule" in self._body(host_client, frozen_stage)

    def test_hidden_without_matches(self, host_client, frozen_stage):
        _delete_matches(frozen_stage)
        assert b"Auto-place schedule" not in self._body(host_client, frozen_stage)

    def test_hidden_before_freeze(self, host_client, draft_stage):
        assert b"Auto-place schedule" not in self._body(host_client, draft_stage)

    def test_hidden_from_viewers(self, viewer_client, public_tournament, frozen_stage):
        assert b"Auto-place schedule" not in self._body(viewer_client, frozen_stage)
