import datetime
import re
import threading
import time
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.db import connection, transaction
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import (
    FieldFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer import warnings as registry
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SWISS,
    Match,
    Referee,
    SoccerStageConfig,
)
from soccer.scheduling import UnplacedReason
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from soccer.views.autoplace import _UNPLACED_REASON_LABELS, _unplaced_detail_text, build_plan
from tests.audit_guard import unlogged_writes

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


def _frozen_at():
    # ``entered_at`` is auto_now_add; a future freeze keeps the gte-entered CHECK deterministic.
    return datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5)


def _unplaced_match(stage, sequence, home=None, away=None, duration=None):
    return MatchFactory(
        stage=stage,
        sequence=sequence,
        home_team=home,
        away_team=away,
        scheduled_start=None,
        field=None,
        duration=duration or datetime.timedelta(minutes=25),
    )


def _no_fit_match(stage, sequence):
    """A match longer than any field window: it can never be placed."""
    return _unplaced_match(stage, sequence, duration=datetime.timedelta(hours=5))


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
        assert (row.importance, row.importance_why) == ("0.20", "Round-robin match")
        assert Referee.objects.get().last_name in row.referee_names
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
        StaffGrant.objects.create(user=committee, tournament=tournament, role="soccer.committee")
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


def _delete_matches(stage):
    Match.objects.filter(stage=stage).delete()


def _disable_autoplace(stage):
    template = stage.league.tournament.schedule_template
    template.autoplace_enabled = False
    template.save()


def _break_timezone(stage):
    stage.league.tournament.timezone = "Not/A/Real/Zone"
    stage.league.tournament.save()


def _another_transaction_waits_on_this_one(timeout=10.0):
    """PostgreSQL: poll ``pg_locks`` until another transaction waits on this one's row locks.

    A row-lock waiter queues on the holder's transaction ID, so this sees exactly the
    transactions blocked by the current one. Returns False after ``timeout`` seconds.
    """
    deadline = time.monotonic() + timeout
    with connection.cursor() as cursor:
        while time.monotonic() < deadline:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'transactionid' "
                "AND NOT granted AND transactionid = xid(pg_current_xact_id())"
            )
            if cursor.fetchone()[0]:
                return True
            time.sleep(0.02)
    return False


def _drop_fields(stage):
    stage.league.tournament.fields.all().delete()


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


def _progress_url(stage):
    return _url(stage, "soccer:stage_progress")


def _place_all(stage):
    """Give every match a time, as a finished auto-place run would."""
    field = stage.league.tournament.fields.get()
    kickoff = datetime.datetime.combine(
        stage.league.tournament.start_date,
        datetime.time(9, 0),
        tzinfo=zoneinfo.ZoneInfo(stage.league.tournament.timezone),
    )
    with unlogged_writes("test data: every match already has a time"):
        Match.objects.filter(stage=stage).update(scheduled_start=kickoff, field=field)


class TestPost:
    @pytest.mark.parametrize("reset", [False, True])
    def test_short_notice_requires_the_displayed_confirmation(
        self, host_client, ready_stage, monkeypatch, reset
    ):
        from soccer import schedule_changes

        tournament = ready_stage.league.tournament
        template = tournament.schedule_template
        template.referees_per_match = 0
        template.save(update_fields=["referees_per_match"])
        start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
        )
        monkeypatch.setattr(
            schedule_changes,
            "timezone",
            SimpleNamespace(now=lambda: start - datetime.timedelta(minutes=10)),
        )
        match = Match.objects.get(stage=ready_stage)
        if reset:
            match.scheduled_start = start + datetime.timedelta(hours=2)
            match.field = tournament.fields.get()
            match.save()
            MatchRefereeFactory(match=match, referee=Referee.objects.get())
        before = (match.scheduled_start, match.field_id, match.version)
        assignments = list(match.match_referees.values_list("pk", flat=True))
        audit_count = LogEntry.objects.get_for_object(match).count()
        data = {"action": "reset"} if reset else {}

        refused = host_client.post(_url(ready_stage), data)

        assert refused.status_code == 200
        confirm = refused.context["autoplace_confirm"]
        assert confirm["kinds"] == [registry.SHORT_NOTICE]
        assert confirm["level"] == registry.AMBER
        html = refused.content.decode()
        assert "less than 30 minutes from now" in html
        assert 'data-confirm-level="amber"' in html and "Schedule anyway" in html
        assert f'name="confirm_kinds" value="{registry.SHORT_NOTICE}"' in html
        assert refused.context["plan"].proposed_placed[0].start_iso == start.isoformat(
            timespec="minutes"
        )
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == before
        assert list(match.match_referees.values_list("pk", flat=True)) == assignments
        assert LogEntry.objects.get_for_object(match).count() == audit_count
        assert f"autoplace_report_{ready_stage.pk}" not in host_client.session
        # A bare amber button without the displayed kinds accepts nothing.
        unconfirmed = host_client.post(_url(ready_stage), {**data, "confirm_blocked": "1"})
        assert unconfirmed.status_code == 200
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == before

        accepted = host_client.post(
            _url(ready_stage),
            {**data, "confirm_blocked": "1", "confirm_kinds": confirm["kinds"]},
        )

        assert accepted.status_code == 302 and accepted.url == _progress_url(ready_stage)
        match.refresh_from_db()
        assert match.scheduled_start == start
        assert match.field_id == tournament.fields.get().pk
        assert not match.match_referees.exists()
        assert host_client.session[f"autoplace_report_{ready_stage.pk}"]["reset"] is reset
        assert any(
            entry.changes.get("confirmed_short_notice") == ["", str(start)]
            for entry in LogEntry.objects.get_for_object(match)
        )

    def test_places_and_lands_on_progress_with_times(self, host_client, ready_stage):
        resp = host_client.post(_url(ready_stage))
        assert resp.url == _progress_url(ready_stage)
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start is not None and match.field is not None
        report = host_client.session[f"autoplace_report_{ready_stage.pk}"]
        assert (report["placed_count"], report["unplaced"], report["reset"]) == (1, [], False)
        [placed] = report["placed"]
        referee = Referee.objects.get()
        assert placed["match_code"] == match.code
        assert placed["field_name"] == "Field 1"
        assert (placed["importance"], placed["importance_why"]) == ("0.20", "Round-robin match")
        assert placed["referee_names"] == f"{referee.first_name} {referee.last_name}"
        # Progress, not a flash, tells the host what happened.
        assert list(get_messages(resp.wsgi_request)) == []

        body = host_client.get(resp.url).content.decode()
        assert "Schedule automatically:" in body and "1 match scheduled" in body
        assert "Importance" in body and "Round-robin match" in body
        assert placed["time_label"] in body  # e.g. "Fri 1 May 09:00", in the tournament's zone
        assert placed["time_label"].endswith("09:00")
        assert f"{referee.first_name} {referee.last_name}" in body
        tournament = ready_stage.league.tournament
        assert reverse("soccer:results_entry", kwargs={"slug": tournament.slug}) in body
        assert "Enter results" in body
        # Every match has a time now, so nothing offers another auto-place run.
        assert _url(ready_stage) not in body
        assert "Run again" not in body
        assert "Back to entries" not in body
        # The report is shown once; the table below keeps the times.
        assert "Schedule automatically:" not in host_client.get(resp.url).content.decode()

    def test_partial_run_lists_the_unplaced_with_reasons_and_fixes(self, host_client, ready_stage):
        placeholder = _no_fit_match(ready_stage, 2)
        resp = host_client.post(_url(ready_stage))
        [row] = host_client.session[f"autoplace_report_{ready_stage.pk}"]["unplaced"]
        assert row["match_code"] == placeholder.code
        assert row["reason"] == "no_valid_slot"
        assert row["reason_label"] == "No valid field + time slot"

        body = host_client.get(resp.url).content.decode()
        assert "1 match scheduled, 1 couldn't be scheduled" in body
        assert placeholder.code in body and "No valid field + time slot" in body
        assert "Schedule them by hand" in body

    def test_too_few_referees_place_the_match_understaffed(
        self, host_client, ready_stage, tournament, league
    ):
        # Two referees pass the check, but the second is only free after the fields close.
        template = tournament.schedule_template
        template.referees_per_match = 2
        template.save()
        late = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=late, league=league)
        evening = datetime.datetime.combine(
            tournament.start_date,
            datetime.time(18, 0),
            tzinfo=zoneinfo.ZoneInfo(tournament.timezone),
        )
        RefereeAvailabilityFactory(
            referee=late, starts_at=evening, ends_at=evening + datetime.timedelta(hours=2)
        )
        preview = host_client.get(_url(ready_stage))
        assert preview.context["plan"].can_run
        assert "will be understaffed" in preview.content.decode()
        resp = host_client.post(_url(ready_stage))
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start is not None  # placed, not left unplaced
        body = host_client.get(resp.url).content.decode()
        assert "1 match scheduled" in body and "couldn't be scheduled" not in body
        assert "Understaffed · 1 match" in body
        assert "1 of 2 referees" in body
        assign = reverse(
            "soccer:match_schedule", kwargs={"slug": tournament.slug, "number": match.number}
        )
        assert f'href="{assign}">Assign referees</a>' in body

    def test_value_error_rerenders_confirm(self, host_client, ready_stage, monkeypatch):
        def boom(*args, **kwargs):
            raise ValueError("boom")

        monkeypatch.setattr("soccer.views.autoplace.autoplace_stage", boom)
        resp = host_client.post(_url(ready_stage))
        assert resp.status_code == 200
        assert b"Automatic scheduling failed." in resp.content
        assert b"boom" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None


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
        StaffGrant.objects.create(
            user=committee, tournament=frozen_stage.league.tournament, role="soccer.committee"
        )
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
        from auditlog.models import LogEntry

        _drop_referees(ready_stage)
        host_client.post(_url(ready_stage), {"action": "without_referees"})
        entry = LogEntry.objects.get_for_object(ready_stage.soccer_config).latest("pk")
        assert entry.changes_dict["referees_per_match"] == ["None", "0"]
        assert entry.additional_data["tournament_id"] == ready_stage.league.tournament_id


class TestNothingLeftToPlace:
    def test_confirm_page_says_why_and_offers_clear_and_rerun(self, host_client, ready_stage):
        _place_all(ready_stage)
        resp = host_client.get(_url(ready_stage))
        plan = resp.context["plan"]
        assert plan.preconditions.passes and not plan.can_run and plan.can_reset
        body = resp.content.decode()
        assert "The stage&#x27;s only match already has a time." in body
        assert "Resolve the failing preconditions" not in body
        assert "Clear the schedule and re-run" in body
        assert "<strong>Replaces:</strong>" in body
        assert "the time and field of 1 match (" in body
        assert "0 referee assignments on them, including anything set by hand" in body

    def test_blocked_reason_mentions_cancelled_matches(self, ready_stage):
        _place_all(ready_stage)
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(stage=ready_stage).update(
                status=Match.Status.CANCELLED, scheduled_start=None, field=None
            )
        assert build_plan(ready_stage).blocked_reason == "The stage's only match is cancelled."
        extra = _unplaced_match(
            ready_stage, 2, *(TeamFactory(league=ready_stage.league) for _ in "ab")
        )
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(pk=extra.pk).update(status=Match.Status.CANCELLED)
        assert build_plan(ready_stage).blocked_reason == "All 2 matches are cancelled."

    def test_blocked_reason_mixes_timed_and_cancelled(self, ready_stage):
        extra = _unplaced_match(
            ready_stage, 2, *(TeamFactory(league=ready_stage.league) for _ in "ab")
        )
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(pk=extra.pk).update(status=Match.Status.CANCELLED)
        _place_all(ready_stage)
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(pk=extra.pk).update(scheduled_start=None, field=None)
        assert build_plan(ready_stage).blocked_reason == (
            "All 2 matches already have a time or a result, or are cancelled."
        )

    def test_empty_run_report_mentions_cancelled_matches(self, host_client, ready_stage):
        extra = _unplaced_match(
            ready_stage, 2, *(TeamFactory(league=ready_stage.league) for _ in "ab")
        )
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(pk=extra.pk).update(status=Match.Status.CANCELLED)
        _place_all(ready_stage)
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(pk=extra.pk).update(scheduled_start=None, field=None)
        resp = host_client.post(_url(ready_stage))  # a plain run with nothing left to place
        body = host_client.get(resp.url).content.decode()
        assert "Nothing was left to schedule: the remaining 1 match is cancelled." in body

    def test_blocked_reason_counts_matches(self, ready_stage):
        _unplaced_match(ready_stage, 2, *(TeamFactory(league=ready_stage.league) for _ in "ab"))
        _place_all(ready_stage)
        assert build_plan(ready_stage).blocked_reason == "All 2 matches already have a time."

    def test_failing_checks_keep_the_precondition_text(self, ready_stage):
        _place_all(ready_stage)
        _drop_fields(ready_stage)
        plan = build_plan(ready_stage)
        assert not plan.can_reset
        assert plan.blocked_reason.startswith("Resolve the failing preconditions")

    def test_clear_and_rerun_replaces_the_schedule(self, host_client, ready_stage):
        _place_all(ready_stage)
        match = Match.objects.get(stage=ready_stage)
        match.scheduled_start += datetime.timedelta(hours=1)  # a hand-made change
        match.save()
        resp = host_client.post(_url(ready_stage), {"action": "reset"})
        assert resp.url == _progress_url(ready_stage)
        match.refresh_from_db()
        assert match.scheduled_start.astimezone(
            zoneinfo.ZoneInfo(ready_stage.league.tournament.timezone)
        ).time() == datetime.time(9, 0)
        assert match.match_referees.count() == 1
        body = host_client.get(resp.url).content.decode()
        assert "Schedule cleared and re-run:" in body

    def test_clear_and_rerun_refused_while_matches_are_unplaced(self, host_client, ready_stage):
        resp = host_client.post(_url(ready_stage), {"action": "reset"})
        assert resp.status_code == 200
        assert b"Nothing was cleared" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None

    def test_clear_and_rerun_rechecks_under_the_schedule_lock(
        self, host_client, ready_stage, monkeypatch
    ):
        """A field window removed while the reset waits for its lock must not clear anything."""
        from soccer import scheduling
        from soccer.models import FieldAvailability
        from soccer.views import autoplace

        _place_all(ready_stage)
        before = Match.objects.get(stage=ready_stage).scheduled_start
        lock = scheduling._lock_tournament_rows
        removed = []

        def lock_after_a_concurrent_delete(stage):
            if not removed:  # the other request commits just before this one gets the lock
                removed.append(
                    FieldAvailability.objects.filter(
                        field__tournament=stage.league.tournament
                    ).delete()
                )
            lock(stage)

        for module in (scheduling, autoplace):
            monkeypatch.setattr(module, "_lock_tournament_rows", lock_after_a_concurrent_delete)
        resp = host_client.post(_url(ready_stage), {"action": "reset"})
        assert removed
        assert resp.status_code == 200
        assert b"Nothing was cleared" in resp.content
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start == before and match.field_id is not None

    def test_clear_and_rerun_reads_the_schedule_settings_under_the_lock(
        self, host_client, ready_stage, monkeypatch
    ):
        """Auto-placement turned off while the reset waits for its lock must not clear anything."""
        from soccer.models import ScheduleTemplate
        from soccer.views import autoplace

        _place_all(ready_stage)
        before = Match.objects.get(stage=ready_stage).scheduled_start
        lock = autoplace._lock_tournament_rows

        def lock_after_settings_change(stage):
            tournament = stage.league.tournament
            assert tournament.schedule_template.autoplace_enabled  # read (and cached) before
            with unlogged_writes("test data: another request changes the schedule settings"):
                ScheduleTemplate.objects.filter(tournament=tournament).update(
                    autoplace_enabled=False
                )
            lock(stage)

        monkeypatch.setattr(autoplace, "_lock_tournament_rows", lock_after_settings_change)
        resp = host_client.post(_url(ready_stage), {"action": "reset"})
        assert resp.status_code == 200
        assert b"Nothing was cleared" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start == before

    @pytest.mark.django_db(transaction=True)
    @pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
    def test_clear_and_rerun_waits_for_an_uncommitted_settings_save(self, host_client, ready_stage):
        """Real row locks: a reset racing a settings save that turns auto-placement off waits
        for it, then refuses."""
        from soccer.models import ScheduleTemplate

        _place_all(ready_stage)
        before = Match.objects.get(stage=ready_stage).scheduled_start
        saving = threading.Event()
        reset_waited = []

        def settings_save():
            try:
                with transaction.atomic():
                    ScheduleTemplate.objects.filter(
                        tournament=ready_stage.league.tournament
                    ).update(autoplace_enabled=False)
                    saving.set()
                    # Commit only once the reset is blocked on this save, so the test cannot
                    # pass by the reset arriving late and reading the committed value.
                    reset_waited.append(_another_transaction_waits_on_this_one())
            finally:
                connection.close()

        def reset():
            try:
                assert saving.wait(timeout=5)
                return host_client.post(_url(ready_stage), {"action": "reset"})
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            saved = pool.submit(settings_save)
            resp = pool.submit(reset).result(timeout=15)
            saved.result(timeout=15)
        assert reset_waited == [True], "the reset never waited on the uncommitted save"
        assert resp.status_code == 200
        assert b"Nothing was cleared" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start == before

    def test_plain_post_rechecks_the_preconditions(self, host_client, ready_stage):
        """A stale confirm page must not place with a field window that is gone."""
        from soccer.models import FieldAvailability

        FieldAvailability.objects.all().delete()  # after the page loaded
        resp = host_client.post(_url(ready_stage))
        assert resp.status_code == 200
        assert b"Nothing was scheduled" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None
        assert f"autoplace_report_{ready_stage.pk}" not in host_client.session

    @pytest.mark.django_db(transaction=True)
    @pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
    def test_plain_post_waits_for_an_uncommitted_field_window_removal(
        self, host_client, ready_stage
    ):
        """Real row locks: a plain run racing a field window removal waits, then refuses."""
        from soccer.models import FieldAvailability

        deleting = threading.Event()
        waited = []

        def remove_windows():
            try:
                with transaction.atomic():
                    FieldAvailability.objects.all().delete()
                    deleting.set()
                    waited.append(_another_transaction_waits_on_this_one())
            finally:
                connection.close()

        def run():
            try:
                assert deleting.wait(timeout=5)
                return host_client.post(_url(ready_stage))
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            removed = pool.submit(remove_windows)
            resp = pool.submit(run).result(timeout=15)
            removed.result(timeout=15)
        assert waited == [True], "the run never waited on the uncommitted removal"
        assert b"Nothing was scheduled" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None

    @pytest.mark.django_db(transaction=True)
    @pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
    def test_clear_and_rerun_waits_for_an_uncommitted_referee_deactivation(
        self, host_client, ready_stage
    ):
        """Real row locks: a referee deactivated while the reset runs either waits for it or is
        seen by it; the match is never left silently unstaffed."""
        _place_all(ready_stage)
        referee = Referee.objects.get()
        deactivating = threading.Event()
        waited = []

        def reset():
            try:
                return host_client.post(_url(ready_stage), {"action": "reset"})
            finally:
                connection.close()

        def deactivate():
            try:
                with transaction.atomic():
                    # Take the referee row first, as a save that began before the reset would.
                    Referee.objects.select_for_update().get(pk=referee.pk)
                    deactivating.set()
                    waited.append(_another_transaction_waits_on_this_one())
                    Referee.objects.filter(pk=referee.pk).update(active=False)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            saving = pool.submit(deactivate)
            assert deactivating.wait(timeout=5)
            resp = pool.submit(reset).result(timeout=15)
            saving.result(timeout=15)
        assert waited == [True], "the reset never waited on the referee row"
        assert resp.status_code in (200, 302)
        match = Match.objects.get(stage=ready_stage)
        # Re-placed after the deactivation committed: with nobody left it is understaffed, and
        # W-26 words it once on the plan page (or the reset refused and kept the schedule).
        if resp.status_code == 302:
            body = host_client.get(resp.url).content.decode()
            assert not match.match_referees.exists()
            # With no active referee left, W-26 drops the per-match "understaffed" line: the
            # match is re-placed and simply has nobody yet (the plan page carries the hint).
            assert match.scheduled_start is not None
            assert "Understaffed" not in body
        else:
            assert match.scheduled_start is not None

    def test_progress_and_fixtures_swap_auto_place_for_rerun(self, host_client, ready_stage):
        unplaced_progress = host_client.get(_progress_url(ready_stage)).content.decode()
        assert "Schedule automatically" in unplaced_progress
        _place_all(ready_stage)
        for name in ("soccer:stage_progress", "tournament:entry_list"):
            body = host_client.get(_url(ready_stage, name)).content.decode()
            assert not re.search(r">\s*Schedule automatically\s*</a>", body), name
            assert "Schedule automatically again" in body, name


class TestOldReportUrl:
    def test_head_does_not_consume_the_report(self, host_client, ready_stage):
        host_client.post(_url(ready_stage))
        assert host_client.head(_progress_url(ready_stage)).status_code == 200
        body = host_client.get(_progress_url(ready_stage)).content.decode()
        assert "1 match scheduled" in body
        assert (
            "1 match scheduled" not in host_client.get(_progress_url(ready_stage)).content.decode()
        )

    def test_redirects_to_progress(self, host_client, frozen_stage):
        resp = host_client.get(_url(frozen_stage, "tournament:stage_autoplace_report"))
        assert resp.status_code == 302
        assert resp.url == _progress_url(frozen_stage)

    def test_progress_renders_a_stashed_report_once(self, host_client, frozen_stage):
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
        url = _progress_url(frozen_stage)
        body = host_client.get(url).content.decode()
        for text in (
            "F1",
            "SF1",
            "No valid field + time slot",
            "0 of 1 needed at Field 1",
            "Add field hours",
            "Add referees",
            "Change referees per match",
        ):
            assert text in body
        assert "No valid field + time slot" not in host_client.get(url).content.decode()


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
        assert b">Schedule automatically</a>" in self._body(host_client, frozen_stage)

    def test_hidden_once_every_match_has_a_time(self, host_client, ready_stage):
        _place_all(ready_stage)
        assert not re.search(
            rb">\s*Schedule automatically\s*</a>", self._body(host_client, ready_stage)
        )

    def test_rerun_link_replaces_it_once_every_match_has_a_time(self, host_client, ready_stage):
        _place_all(ready_stage)
        body = self._body(host_client, ready_stage)
        assert (
            body.count(b"Schedule automatically again") == 1
        )  # the Auto-place button of the calendar box
        assert _url(ready_stage).encode() in body

    def test_rerun_link_hidden_when_nothing_can_be_cleared(self, host_client, ready_stage):
        _place_all(ready_stage)
        with unlogged_writes("test data: match status and slot"):
            Match.objects.filter(stage=ready_stage).update(status=Match.Status.COMPLETED)
        assert b"Schedule automatically again" not in self._body(host_client, ready_stage)

    def test_rerun_link_hidden_from_viewers(self, viewer_client, public_tournament, ready_stage):
        _place_all(ready_stage)
        assert b"Schedule automatically again" not in self._body(viewer_client, ready_stage)

    def test_progress_shows_the_rerun_link_once_every_match_has_a_time(
        self, host_client, ready_stage
    ):
        assert (
            b"Schedule automatically again"
            not in host_client.get(_progress_url(ready_stage)).content
        )
        _place_all(ready_stage)
        body = host_client.get(_progress_url(ready_stage)).content
        assert b"Schedule automatically again" in body and _url(ready_stage).encode() in body

    def test_hidden_without_matches(self, host_client, frozen_stage):
        _delete_matches(frozen_stage)
        assert b">Schedule automatically</a>" not in self._body(host_client, frozen_stage)

    def test_hidden_before_freeze(self, host_client, draft_stage):
        assert b">Schedule automatically</a>" not in self._body(host_client, draft_stage)

    def test_hidden_from_viewers(self, viewer_client, public_tournament, frozen_stage):
        assert b">Schedule automatically</a>" not in self._body(viewer_client, frozen_stage)


class TestFromTheFixturesPage:
    """The fixtures page's Auto-place button sends the host through this page and back (``next``)."""

    def _page(self, stage):
        return _url(stage, "tournament:entry_list")

    def test_the_button_names_the_page_to_come_back_to(self, host_client, ready_stage):
        body = host_client.get(self._page(ready_stage)).content.decode()
        assert f'href="{_url(ready_stage)}?next={quote(self._page(ready_stage))}"' in body

    def test_confirm_page_cancels_and_posts_back_to_the_page(self, host_client, ready_stage):
        page = self._page(ready_stage)
        resp = host_client.get(_url(ready_stage), {"next": page})
        assert resp.context["cancel_url"] == page
        assert f'<input type="hidden" name="next" value="{page}">' in resp.content.decode()

    def test_post_places_and_returns_to_the_page_with_a_message(self, host_client, ready_stage):
        page = self._page(ready_stage)
        resp = host_client.post(_url(ready_stage), {"next": page}, follow=True)
        assert resp.redirect_chain[-1][0] == page
        assert Match.objects.get(stage=ready_stage).scheduled_start is not None
        assert any(
            "Scheduled automatically 1 match." in m.message for m in resp.context["messages"]
        )
        # The report is still there for Progress.
        assert host_client.get(_progress_url(ready_stage)).status_code == 200

    def test_an_offsite_next_is_ignored(self, host_client, ready_stage):
        resp = host_client.post(_url(ready_stage), {"next": "https://evil.example/x"})
        assert resp.url == _progress_url(ready_stage)


class TestOneRound:
    """W-4: the host may place one round of a stage instead of all of it."""

    @pytest.fixture
    def two_rounds(self, ready_stage):
        # Only Swiss rounds are stored (``stage_round``); a Swiss stage plans every round ahead.
        first = Match.objects.get(stage=ready_stage)
        home, away = first.home_team, first.away_team
        round_1 = StageRoundFactory(stage=ready_stage, index=1)
        round_2 = StageRoundFactory(stage=ready_stage, index=2)
        with unlogged_writes("test data: turn the stage into a Swiss one"):
            Match.objects.filter(pk=first.pk).update(stage_round=round_1)
            type(ready_stage).objects.filter(pk=ready_stage.pk).update(stage_type=STAGE_TYPE_SWISS)
        ready_stage.refresh_from_db()
        second = MatchFactory(
            stage=ready_stage,
            sequence=2,
            home_team=home,
            away_team=away,
            stage_round=round_2,
            scheduled_start=None,
            field=None,
            duration=datetime.timedelta(minutes=25),
        )
        return ready_stage, first.pk, second.pk

    def test_the_confirm_page_offers_the_rounds_and_previews_the_picked_one(
        self, host_client, two_rounds
    ):
        stage, first, _second = two_rounds
        body = host_client.get(_url(stage)).content.decode()
        assert "Round 1 only (1 match)" in body and "Round 2 only (1 match)" in body
        plan = build_plan(stage, 1)
        assert plan.pending_match_count == 1
        assert [p.match_pk for p in plan.proposed_placed] == [first]
        assert build_plan(stage).pending_match_count == 2

    def test_posting_a_round_places_only_that_round(self, host_client, two_rounds):
        stage, first, second = two_rounds
        host_client.post(_url(stage) + "?round=1")
        assert Match.objects.get(pk=first).scheduled_start is not None
        assert Match.objects.get(pk=second).scheduled_start is None

    def test_without_a_round_the_whole_stage_is_placed(self, host_client, two_rounds):
        stage, first, second = two_rounds
        host_client.post(_url(stage))
        assert Match.objects.get(pk=first).scheduled_start is not None
        assert Match.objects.get(pk=second).scheduled_start is not None
