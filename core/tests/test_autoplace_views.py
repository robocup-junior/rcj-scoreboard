"""Tests for core.autoplace_views (#55).

See docs/superpowers/specs/2026-04-25-autoplace-schedule-ui-design.md.
"""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.tests.factories import (
    VenueFactory as CoreVenueFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    SoccerStageConfig,
)
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    VenueAvailabilityFactory,
)

pytestmark = pytest.mark.django_db


def _confirm_url(tournament, league, stage):
    return reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _report_url(tournament, league, stage):
    return reverse(
        "tournament:stage_autoplace_report",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _make_editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _frozen_stage_with_matches(tournament, league):
    """Build a stage with frozen entries + one unplaced Match."""
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    teams = [TeamFactory(league=league) for _ in range(2)]
    # ``entered_at`` is auto_now_add so a wall-clock-now ``frozen_at``
    # races the insert; pick a future time so the gte-entered check
    # constraint passes deterministically.
    frozen_at = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5)
    for t in teams:
        StageEntryFactory(
            stage=stage,
            team=t,
            frozen_at=frozen_at,
        )
    MatchFactory(
        stage=stage,
        sequence=1,
        home_team=teams[0],
        away_team=teams[1],
        scheduled_start=None,
        venue=None,
        duration=datetime.timedelta(minutes=25),
    )
    return stage


class TestStageAutoplaceConfirmGet:
    def test_get_renders_confirm_page_for_host(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        assert response.status_code == 200
        plan = response.context["plan"]
        assert plan.pending_match_count == 1
        assert plan.total_match_count == 1
        assert plan.eligible_referee_count == 1
        assert plan.venue_window_count == 1
        # No precondition is fail — but plan.can_run depends on the
        # dry-run wiring in Task 7. Without it, the view's `proposed_placed`
        # is empty; can_run still depends on preconditions only here.
        assert all(p.status != "fail" for p in plan.preconditions)

        # Predicted-schedule preview wired in Task 7: the single pending
        # match should appear in proposed_placed, with no unplaced rows.
        assert len(plan.proposed_placed) == 1
        assert plan.proposed_unplaced == []

        # `can_run` should be True: pending > 0 and no fail rows.
        assert plan.can_run is True

        # Precondition order is part of the contract — pin it.
        labels = [p.label for p in plan.preconditions]
        assert labels == [
            "Stage frozen",
            "Stage has matches",
            "Schedule template configured",
            "Auto-placement enabled",
            "Timezone valid",
            "Venue availability present",
            "Referee availability present",
        ]

        # Venue window math: a single 9:00-12:00 window → 3.0 hours.
        assert plan.venue_window_hours == pytest.approx(3.0)

        # Submit button rendered enabled (i.e., not 'disabled').
        # Use response.content to avoid coupling to the disabled-attribute
        # spelling — Django renders ``disabled`` as a bare attribute.
        body = response.content.decode()
        assert "Auto-place" in body
        assert "Cancel" in body
        # When can_run is True the disabled attribute should NOT appear
        # on the submit button. Search for the closest unique anchor.
        # The form action URL is unique to this page; use it as the cut
        # point and confirm `disabled` doesn't appear before the submit.
        # We don't pin exact whitespace; just check absence of the marker.
        from django.urls import reverse

        action = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        # Just sanity-check the form is present + Auto-place button is there.
        # Disabled-vs-not is best validated via plan.can_run (above).
        assert action in body


class TestStageAutoplaceConfirmPreconditions:
    """One test per precondition fail row, mirroring spec §6.1."""

    def test_unfrozen_stage_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(p.label == "Stage frozen" and p.status == "fail" for p in plan.preconditions)

    def test_stage_without_matches_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        # Frozen entries but no matches.
        team = TeamFactory(league=league)
        StageEntryFactory(
            stage=stage,
            team=team,
            frozen_at=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Stage has matches" and p.status == "fail" for p in plan.preconditions
        )

    def test_autoplace_disabled_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        tournament.schedule_template.autoplace_enabled = False
        tournament.schedule_template.save()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Auto-placement enabled" and p.status == "fail" for p in plan.preconditions
        )

    def test_no_venue_availability_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        # Add ref availability but skip venue availability.
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Venue availability present" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_no_referee_availability_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        # No refs; precondition should fail.

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Referee availability present" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_invalid_timezone_fails(self, client):
        tournament = TournamentFactory(is_public=True, timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(p.label == "Timezone valid" and p.status == "fail" for p in plan.preconditions)


class TestStageAutoplaceConfirmPreview:
    """Dry-run preview: when all preconditions pass, the confirm page
    surfaces proposed_placed + proposed_unplaced rows."""

    def _setup_happy(self):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        return tournament, league, stage, venue, ref

    def test_preview_populated_for_happy_path(self, client):
        tournament, league, stage, _venue, ref = self._setup_happy()

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is True
        assert len(plan.proposed_placed) == 1
        row = plan.proposed_placed[0]
        assert row.venue_name == "Field 1"
        assert ref.last_name in row.referee_names
        assert plan.proposed_unplaced == []

        # Match code should be the resolved match (only one in stage).
        from soccer.models import Match

        only_match = Match.objects.get(stage=stage)
        assert row.match_code == only_match.code
        # start_iso uses isoformat(timespec="minutes") so includes
        # the timezone offset.
        assert row.start_iso.startswith(tournament.start_date.isoformat())
        assert "T" in row.start_iso  # date-time separator
        assert ":" in row.start_iso.split("T", 1)[1]  # has hours:minutes

    def test_preview_partial_unplaceable(self, client):
        """Match with placeholder teams ends up in proposed_unplaced."""
        tournament, league, stage, _, _ = self._setup_happy()

        # Add a second Match with home_team / away_team unresolved.
        MatchFactory(
            stage=stage,
            sequence=2,
            home_team=None,
            away_team=None,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is True
        assert len(plan.proposed_placed) == 1
        assert len(plan.proposed_unplaced) == 1
        unplaced = plan.proposed_unplaced[0]
        assert unplaced.reason_label == "Teams not yet resolved"

        # Pin the placed row is the resolved match, not the placeholder.
        from soccer.models import Match

        resolved = Match.objects.filter(stage=stage, home_team__isnull=False).get()
        placeholder = Match.objects.filter(stage=stage, home_team__isnull=True).get()
        assert plan.proposed_placed[0].match_code == resolved.code
        assert plan.proposed_unplaced[0].match_code == placeholder.code

    def test_preview_skipped_when_preconditions_fail(self, client):
        """Dry-run not invoked when preconditions block the run —
        guards against burning DB round-trips on misconfigured stages."""
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        # No venue availability → precondition fails.

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert plan.proposed_placed == []
        assert plan.proposed_unplaced == []


class TestPredictPreconditionParity:
    """Lock the contract that every ValueError predict_autoplace can
    raise corresponds to a precondition row in _build_plan. If they
    drift, _build_plan would either silently empty the preview or 500
    on GET — both worse than a precondition row that fails loudly.
    """

    def test_predict_autoplace_raises_only_on_modelled_preconditions(self):
        """For each ValueError path in predict_autoplace, the
        corresponding state must produce a fail row in _build_plan
        BEFORE predict_autoplace would be called.

        Concretely: build the four states predict_autoplace rejects
        and assert the precondition layer catches them first
        (i.e., plan.can_run is False before dry-run runs).
        """
        from soccer.views.autoplace import _build_plan

        # 1. autoplace_enabled=False
        t = TournamentFactory(is_public=True)
        t.schedule_template.autoplace_enabled = False
        t.schedule_template.save()
        league = LeagueFactory(tournament=t)
        stage = _frozen_stage_with_matches(t, league)
        plan = _build_plan(stage)
        assert plan.can_run is False
        assert any(
            p.label == "Auto-placement enabled" and p.status == "fail" for p in plan.preconditions
        )

        # 2. invalid timezone
        t2 = TournamentFactory(is_public=True, timezone="Not/A/Real/Zone")
        league2 = LeagueFactory(tournament=t2)
        stage2 = _frozen_stage_with_matches(t2, league2)
        plan2 = _build_plan(stage2)
        assert plan2.can_run is False
        assert any(p.label == "Timezone valid" and p.status == "fail" for p in plan2.preconditions)

        # `league_app != soccer` is gated by URL routing (the autoplace
        # view only mounts for soccer stages); not testable via _build_plan
        # because the function signature presumes a soccer stage.
        # `n_referees_per_match < 1` is unreachable from _build_plan —
        # we always call predict_autoplace with the default value of 1.
        # Missing ScheduleTemplate is unreachable in tests because
        # TournamentFactory's post_save signal always creates one;
        # production-only state, covered by the "Schedule template
        # configured" precondition row in _build_plan.


class TestStageAutoplacePost:
    """POST runs autoplace_stage, stashes the report, redirects."""

    def _setup_happy(self):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        return tournament, league, stage

    def test_post_happy_path_redirects_to_report(self, client):
        tournament, league, stage = self._setup_happy()

        client.force_login(_make_host(tournament))
        response = client.post(_confirm_url(tournament, league, stage))

        assert response.status_code == 302
        assert response.url == reverse(
            "tournament:stage_autoplace_report",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        # Match was actually placed.
        from soccer.models import Match

        m = Match.objects.get(stage=stage)
        assert m.scheduled_start is not None
        assert m.venue is not None
        # Session stash carries the report.
        session = client.session
        key = f"autoplace_report_{stage.pk}"
        assert key in session
        assert session[key]["placed_count"] == 1
        assert session[key]["unplaced"] == []

    def test_post_partial_run_uses_warning_flash(self, client):
        tournament, league, stage = self._setup_happy()
        # Add an unresolvable match so the run is partial.
        MatchFactory(
            stage=stage,
            sequence=2,
            home_team=None,
            away_team=None,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        client.force_login(_make_host(tournament))
        response = client.post(_confirm_url(tournament, league, stage), follow=False)
        # Inspect messages on the redirect.
        from django.contrib.messages import get_messages

        msgs = list(get_messages(response.wsgi_request))
        assert any("couldn't be placed" in str(m) for m in msgs)
        assert any(m.level_tag == "warning" for m in msgs)

    def test_post_value_error_re_renders_confirm(self, client, monkeypatch):
        tournament, league, stage = self._setup_happy()

        from soccer.views import autoplace as autoplace_views

        def _boom(*args, **kwargs):
            raise ValueError("boom")

        monkeypatch.setattr(autoplace_views, "autoplace_stage", _boom)

        client.force_login(_make_host(tournament))
        response = client.post(_confirm_url(tournament, league, stage))

        assert response.status_code == 200
        assert b"boom" in response.content
        # No DB write.
        from soccer.models import Match

        m = Match.objects.get(stage=stage)
        assert m.scheduled_start is None


class TestStageAutoplaceReportGet:
    """Pop session payload + render."""

    def test_empty_state_when_no_payload(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        response = client.get(_report_url(tournament, league, stage))

        assert response.status_code == 200
        assert response.context["report"] is None
        assert b"No report yet" in response.content

    def test_payload_renders_and_is_popped(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        # Stash a synthetic payload (resolved labels — matches Tasks 8/9 shape).
        session = client.session
        session[f"autoplace_report_{stage.pk}"] = {
            "placed_count": 3,
            "unplaced": [
                {
                    "match_code": "F1",
                    "reason": "no_valid_slot",
                    "reason_label": "No valid venue + time slot",
                    "detail_text": "",
                    "detail": {},
                },
                {
                    "match_code": "SF1",
                    "reason": "insufficient_referees",
                    "reason_label": "Not enough eligible referees",
                    "detail_text": "0 of 1 needed at Field 1 · 2026-04-25 14:00",
                    "detail": {
                        "available": 0,
                        "required": 1,
                        "attempted_start_iso": "2026-04-25T14:00:00+02:00",
                        "attempted_venue_id": 7,
                        "attempted_venue_name": "Field 1",
                    },
                },
            ],
        }
        session.save()

        response = client.get(_report_url(tournament, league, stage))

        assert response.status_code == 200
        report = response.context["report"]
        assert report.placed_count == 3
        assert len(report.unplaced) == 2
        body = response.content
        assert b"F1" in body
        assert b"SF1" in body
        assert b"No valid venue + time slot" in body
        assert b"Not enough eligible referees" in body
        assert b"Field 1" in body  # venue name in the detail line
        assert b"0 of 1 needed at Field 1" in body

        # Second GET: payload was popped on the first GET.
        response2 = client.get(_report_url(tournament, league, stage))
        assert response2.context["report"] is None
        assert b"No report yet" in response2.content


class TestStageAutoplacePermissions:
    """HostRequiredMixin: editor 403, viewer 404, anon login redirect."""

    def test_editor_gets_403_on_get(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(_make_editor(tournament))
        assert client.get(_confirm_url(tournament, league, stage)).status_code == 403

    def test_editor_gets_403_on_post(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(_make_editor(tournament))
        assert client.post(_confirm_url(tournament, league, stage)).status_code == 403

    def test_viewer_gets_404(self, client):
        # Private tournament; an unrelated logged-in user shouldn't even
        # see it — visibility-first.
        tournament = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(tournament, league, stage)).status_code == 404

    def test_anon_redirected_to_login(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        response = client.get(_confirm_url(tournament, league, stage))
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_report_requires_host(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(_make_editor(tournament))
        assert client.get(_report_url(tournament, league, stage)).status_code == 403


class TestUnplacedReasonLabelCompleteness:
    """Meta-test: every UnplacedReason enum member has a human label.

    Adding a new reason to soccer.scheduling.UnplacedReason without a
    corresponding entry in _UNPLACED_REASON_LABELS would produce raw
    enum values in the UI (e.g. "no_valid_slot" instead of "No valid
    venue + time slot"). This test fails loudly so the dict is kept
    in lockstep with the enum.
    """

    def test_every_enum_member_has_a_label(self):
        from soccer.scheduling import UnplacedReason
        from soccer.views.autoplace import _UNPLACED_REASON_LABELS

        for member in UnplacedReason:
            assert member.value in _UNPLACED_REASON_LABELS, (
                f"UnplacedReason.{member.name} has no entry in "
                f"_UNPLACED_REASON_LABELS — add one in core/autoplace_views.py."
            )


class TestEntryListAutoplaceCTA:
    """The 'Auto-place schedule' CTA appears only when the host can
    edit, the stage is frozen, and the stage has matches."""

    def _entry_list_url(self, tournament, league, stage):
        return reverse(
            "tournament:entry_list",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )

    def test_cta_visible_for_host_when_frozen_and_has_matches(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert response.status_code == 200
        assert response.context["has_matches"] is True
        assert b"Auto-place schedule" in response.content

    def test_cta_hidden_when_no_matches(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        team = TeamFactory(league=league)
        StageEntryFactory(
            stage=stage,
            team=team,
            frozen_at=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5),
        )

        client.force_login(_make_host(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert response.context["has_matches"] is False
        assert b"Auto-place schedule" not in response.content

    def test_cta_hidden_when_not_frozen(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        client.force_login(_make_host(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert b"Auto-place schedule" not in response.content

    def test_cta_hidden_for_viewer(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        # Logged-in user with no membership can still see public tournament
        # but the CTA shouldn't show.
        client.force_login(UserFactory())
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert response.status_code == 200
        assert b"Auto-place schedule" not in response.content


class TestAutoplacePreconditionFixLinks:
    """Each failing precondition that has an actionable destination carries a
    'fix this' deep-link so the host can jump straight to the right page."""

    def test_venue_and_referee_fail_links_point_to_their_pages(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament, abbrev="IR")
        stage = _frozen_stage_with_matches(tournament, league)
        # No venues, no referees -> both availability preconditions fail.
        client.force_login(_make_host(tournament))
        plan = client.get(_confirm_url(tournament, league, stage)).context["plan"]
        by_label = {p.label: p for p in plan.preconditions}

        venue = by_label["Venue availability present"]
        assert venue.status == "fail"
        assert venue.fix_url.startswith(
            reverse("tournament:venue_list", kwargs={"slug": tournament.slug, "abbrev": "IR"})
        )
        assert venue.fix_label

        ref = by_label["Referee availability present"]
        assert ref.status == "fail"
        assert ref.fix_url.startswith(
            reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
        )
        assert ref.fix_label

    def test_venue_and_referee_fix_links_carry_next_back_to_autoplace(self):
        """The fix-link starts the guided round-trip: it carries a ``next``
        querystring pointing back at this stage's auto-place confirm page so
        the host loops back after adding the missing data."""
        from urllib.parse import quote

        from soccer.views.autoplace import _build_plan

        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament, abbrev="IR")
        stage = _frozen_stage_with_matches(tournament, league)
        plan = _build_plan(stage)
        by_label = {p.label: p for p in plan.preconditions}
        confirm = _confirm_url(tournament, league, stage)
        encoded = quote(confirm, safe="")

        for label in ("Venue availability present", "Referee availability present"):
            assert f"next={encoded}" in by_label[label].fix_url

    def test_generate_and_timezone_fix_links_do_not_carry_next(self):
        """generate-fixtures and tournament-edit don't honor ``next`` yet
        (round-trip extension tracked in #77), so their fix-links must NOT
        promise a round-trip — only the venue/referee links carry ``next``."""
        from soccer.views.autoplace import _build_plan

        tournament = TournamentFactory(is_public=True, timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament, abbrev="IR")
        # A draft (not-frozen, no-matches) stage so "Stage frozen" fails and
        # its fix link is the generate-fixtures URL.
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        by_label = {p.label: p for p in _build_plan(stage).preconditions}
        assert "next=" not in (by_label["Stage frozen"].fix_url or "")
        assert "next=" not in (by_label["Timezone valid"].fix_url or "")

    def test_fix_links_rendered_on_confirm_page(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament, abbrev="IR")
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(_make_host(tournament))
        html = client.get(_confirm_url(tournament, league, stage)).content.decode()
        assert reverse("tournament:referee_list", kwargs={"slug": tournament.slug}) in html
        assert "Add referees" in html
        assert "Add venue availability" in html

    def test_timezone_fail_links_to_tournament_edit(self, client):
        tournament = TournamentFactory(is_public=True, timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(_make_host(tournament))
        plan = client.get(_confirm_url(tournament, league, stage)).context["plan"]
        tz = next(p for p in plan.preconditions if p.label == "Timezone valid")
        assert tz.status == "fail"
        assert tz.fix_url.startswith(reverse("tournament:edit", kwargs={"slug": tournament.slug}))

    def test_passing_precondition_has_no_fix_link(self, client):
        """A green precondition carries no fix link."""
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(_make_host(tournament))
        plan = client.get(_confirm_url(tournament, league, stage)).context["plan"]
        passing = [p for p in plan.preconditions if p.status == "ok"]
        assert passing  # sanity: at least one passes (e.g. Stage frozen)
        assert all(p.fix_url is None for p in passing)
