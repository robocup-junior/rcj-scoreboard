"""Auto-place runs: posting, clear and re-run, and the progress report."""

import datetime
import threading
import time
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.db import connection, transaction
from django.urls import reverse

from core.tests.autoplace_views_helpers import (
    _drop_fields,
    _no_fit_match,
    _place_all,
    _progress_url,
    _unplaced_match,
    _url,
)
from core.tests.autoplace_views_helpers import draft_stage as draft_stage
from core.tests.autoplace_views_helpers import frozen_stage as frozen_stage
from core.tests.autoplace_views_helpers import ready_stage as ready_stage
from core.tests.factories import TeamFactory
from soccer.models import Match, Referee
from soccer.schedule import warnings as registry
from soccer.tests.factories import (
    MatchRefereeFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from soccer.views.autoplace import AutoplacePlan, build_plan
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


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


class TestPost:
    def test_short_notice_requires_the_displayed_confirmation(
        self, host_client, ready_stage, monkeypatch
    ):
        from soccer.schedule import changes as schedule_changes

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
        # A plain run first, then a clear and re-run of what it placed (with a referee on it).
        for reset in (False, True):
            if reset:
                match.refresh_from_db()
                match.scheduled_start = start + datetime.timedelta(hours=2)
                match.save()
                MatchRefereeFactory(match=match, referee=Referee.objects.get())
            match.refresh_from_db()
            before = (match.scheduled_start, match.field_id, match.version)
            assignments = list(match.match_referees.values_list("pk", flat=True))
            audit_count = LogEntry.objects.get_for_object(match).count()
            data = {"action": "reset"} if reset else {}

            refused = host_client.post(_url(ready_stage), data)

            assert refused.status_code == 200, reset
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
            session = host_client.session
            session.pop(f"autoplace_report_{ready_stage.pk}", None)
            session.save()

    @pytest.mark.sweep
    def test_places_and_lands_on_progress_with_times(self, host_client, ready_stage):
        resp = host_client.post(_url(ready_stage))
        assert resp.url == _progress_url(ready_stage)
        assert host_client.head(resp.url).status_code == 200  # a HEAD does not consume the report
        match = Match.objects.get(stage=ready_stage)
        assert match.scheduled_start is not None and match.field is not None
        report = host_client.session[f"autoplace_report_{ready_stage.pk}"]
        assert (report["placed_count"], report["unplaced"], report["reset"]) == (1, [], False)
        [placed] = report["placed"]
        referee = Referee.objects.get()
        assert placed["match_code"] == match.code
        assert placed["field_name"] == "Field 1"
        assert (placed["importance"], placed["importance_why"]) == ("0.20", "Round-robin match")
        assert placed["referee_names"] == referee.person.full_name
        # Progress, not a flash, tells the host what happened.
        assert list(get_messages(resp.wsgi_request)) == []

        body = host_client.get(resp.url).content.decode()
        assert "Schedule automatically:" in body and "1 match scheduled" in body
        assert "Importance" in body and "Round-robin match" in body
        assert placed["time_label"] in body  # e.g. "Fri 1 May 09:00 BST", in the tournament's zone
        tz = zoneinfo.ZoneInfo(ready_stage.league.tournament.timezone)
        local = match.scheduled_start.astimezone(tz)
        assert placed["time_label"].endswith(f"09:00 {local:%Z}")
        assert referee.person.full_name in body
        tournament = ready_stage.league.tournament
        assert reverse("soccer:results_entry", kwargs={"slug": tournament.slug}) in body
        assert "Enter results" in body
        # Every match has a time now, so nothing offers another auto-place run.
        assert _url(ready_stage) not in body
        assert "Run again" not in body
        assert "Back to entries" not in body
        # The report is shown once; the table below keeps the times.
        assert "Schedule automatically:" not in host_client.get(resp.url).content.decode()

    def test_partial_run_lists_the_unplaced_with_reasons_and_fixes(
        self, host_client, ready_stage, monkeypatch
    ):
        placeholder = _no_fit_match(ready_stage, 2)
        with monkeypatch.context() as patched:  # a ValueError re-renders the confirm page

            def boom(*args, **kwargs):
                raise ValueError("boom")

            patched.setattr("soccer.views.autoplace.autoplace_stage", boom)
            resp = host_client.post(_url(ready_stage))
            assert resp.status_code == 200
            assert b"Automatic scheduling failed." in resp.content
            assert b"boom" in resp.content
            assert Match.objects.get(stage=ready_stage, sequence=1).scheduled_start is None
        resp = host_client.post(_url(ready_stage))
        [row] = host_client.session[f"autoplace_report_{ready_stage.pk}"]["unplaced"]
        assert row["match_code"] == placeholder.code
        assert row["reason"] == "no_valid_slot"
        assert row["reason_label"] == "No valid field + time slot"

        body = host_client.get(resp.url).content.decode()
        assert "1 match scheduled, 1 couldn't be scheduled" in body
        assert placeholder.code in body and "No valid field + time slot" in body
        assert "Schedule them by hand" in body

    @pytest.mark.sweep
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
        PersonAvailabilityFactory(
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


class TestNothingLeftToPlace:
    @pytest.mark.parametrize(
        ("counts", "reason"),
        [
            ({"total": 1, "cancelled": 1}, "The stage's only match is cancelled."),
            ({"total": 2, "cancelled": 2}, "All 2 matches are cancelled."),
            ({"total": 2, "timed": 2}, "All 2 matches already have a time."),
            (
                {"total": 2, "timed": 1, "cancelled": 1},
                "All 2 matches already have a time or a result, or are cancelled.",
            ),
            ({"total": 1, "timed": 1}, "The stage's only match already has a time."),
            ({"total": 0}, "There are no matches to schedule."),
        ],
    )
    def test_the_plan_says_why_nothing_can_be_placed(self, counts, reason):
        """The words, from the plan alone (no database): the page and run tests below use them."""
        plan = AutoplacePlan(
            stage_type_display="Round Robin",
            pending_match_count=0,
            total_match_count=counts["total"],
            timed_match_count=counts.get("timed", 0),
            cancelled_match_count=counts.get("cancelled", 0),
            clearable_match_count=counts.get("timed", 0),
            field_window_count=1,
            field_window_hours=3,
            eligible_referee_count=1,
        )
        assert plan.blocked_reason == reason
        assert plan.can_reset is (counts.get("timed", 0) > 0 and plan.nothing_to_place)
        plan.preconditions.fail("Field hours", "none")
        assert plan.blocked_reason.startswith("Resolve the failing preconditions")
        assert not plan.can_reset

    @pytest.mark.sweep
    def test_the_confirm_page_offers_the_reset_and_a_plain_run_says_what_was_left(
        self, host_client, ready_stage
    ):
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
        # A cancelled match without a time is not left to schedule.
        extra = _unplaced_match(
            ready_stage, 2, *(TeamFactory(league=ready_stage.league) for _ in "ab")
        )
        with unlogged_writes("test data: match status"):
            Match.objects.filter(pk=extra.pk).update(status=Match.Status.CANCELLED)
        resp = host_client.post(_url(ready_stage))  # a plain run with nothing left to place
        body = host_client.get(resp.url).content.decode()
        assert "Nothing was left to schedule: the remaining 1 match is cancelled." in body
        # With the field windows gone the plan fails its preconditions and cannot reset.
        _drop_fields(ready_stage)
        plan = build_plan(ready_stage)
        assert not plan.can_reset
        assert plan.blocked_reason.startswith("Resolve the failing preconditions")

    def test_clear_and_rerun_is_refused_while_matches_are_unplaced(self, host_client, ready_stage):
        """The confirmed clear and re-run that places is in ``test_short_notice_requires_the_
        displayed_confirmation`` (its ``reset`` round); this is its refusal."""
        refused = host_client.post(_url(ready_stage), {"action": "reset"})
        assert refused.status_code == 200, "refused while matches are unplaced"
        assert b"Nothing was cleared" in refused.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None

    @pytest.mark.sweep
    def test_clear_and_rerun_rechecks_under_the_schedule_lock(
        self, host_client, ready_stage, monkeypatch
    ):
        """A field window removed while the reset waits for its lock must not clear anything."""
        from soccer.models import FieldAvailability
        from soccer.schedule import autoplace as scheduling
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

    @pytest.mark.sweep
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

    @pytest.mark.sweep  # the monkeypatched recheck above keeps the rule in the default run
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

    @pytest.mark.sweep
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

    @pytest.mark.sweep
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


class TestOldReportUrl:
    def test_redirects_to_progress_which_renders_a_stashed_report_once(
        self, host_client, frozen_stage
    ):
        resp = host_client.get(_url(frozen_stage, "tournament:stage_autoplace_report"))
        assert resp.status_code == 302
        assert resp.url == _progress_url(frozen_stage)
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
