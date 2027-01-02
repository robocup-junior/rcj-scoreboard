"""Auto-place runs: posting, clear and re-run, and the progress report."""

import datetime
import re
import zoneinfo
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from auditlog.models import LogEntry

from core.tests.autoplace_views_helpers import (
    _no_fit_match,
    _progress_url,
    _url,
)
from core.tests.autoplace_views_helpers import draft_stage as draft_stage
from core.tests.autoplace_views_helpers import frozen_stage as frozen_stage
from core.tests.autoplace_views_helpers import ready_stage as ready_stage
from soccer.models import Match, Referee
from soccer.schedule import warnings as registry
from soccer.tests.factories import (
    MatchRefereeFactory,
)
from soccer.views.autoplace import AutoplacePlan

pytestmark = pytest.mark.django_db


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

    def test_clear_and_rerun_is_refused_while_matches_are_unplaced(self, host_client, ready_stage):
        """The confirmed clear and re-run that places is in ``test_short_notice_requires_the_
        displayed_confirmation`` (its ``reset`` round); this is its refusal."""
        refused = host_client.post(_url(ready_stage), {"action": "reset"})
        assert refused.status_code == 200, "refused while matches are unplaced"
        assert b"Nothing was cleared" in refused.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None

    def test_plain_post_rechecks_the_preconditions(self, host_client, ready_stage):
        """A stale confirm page must not place with a field window that is gone."""
        from soccer.models import FieldAvailability

        FieldAvailability.objects.all().delete()  # after the page loaded
        resp = host_client.post(_url(ready_stage))
        assert resp.status_code == 200
        assert b"Nothing was scheduled" in resp.content
        assert Match.objects.get(stage=ready_stage).scheduled_start is None
        assert f"autoplace_report_{ready_stage.pk}" not in host_client.session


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


def _window(stage, start, end):
    """The posted time window on the tournament's first day (``HH:MM`` or any other text)."""
    day = stage.league.tournament.start_date.isoformat()
    values = {"from": start, "until": end}
    return {k: f"{day}T{v}" if ":" in v else v for k, v in values.items()}


def test_the_typed_time_window_is_scheduled(host_client, ready_stage):
    tz = zoneinfo.ZoneInfo(ready_stage.league.tournament.timezone)

    assert (
        host_client.post(_url(ready_stage), _window(ready_stage, "10:30", "11:30")).status_code
        == 302
    )

    match = Match.objects.get(stage=ready_stage)
    start = match.scheduled_start.astimezone(tz)
    assert start.time() >= datetime.time(10, 30)
    assert (start + match.duration).time() <= datetime.time(11, 30)


def test_show_previews_what_was_typed_without_scheduling(host_client, ready_stage):
    window = _window(ready_stage, "10:30", "11:30")
    data = {"action": "show", "round": "", "csrfmiddlewaretoken": "x", **window}

    resp = host_client.post(_url(ready_stage), data)

    assert resp.url == f"{_url(ready_stage)}?{urlencode(window)}"
    [row] = host_client.get(resp.url).context["plan"].proposed_placed
    assert datetime.datetime.fromisoformat(row.start_iso).time() >= datetime.time(10, 30)
    assert Match.objects.get(stage=ready_stage).scheduled_start is None


def test_the_short_notice_confirmation_keeps_the_time_window(host_client, ready_stage, monkeypatch):
    from soccer.schedule import changes as schedule_changes

    tournament = ready_stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    opens = datetime.datetime.combine(tournament.start_date, datetime.time(10, 30), tzinfo=tz)
    window = _window(ready_stage, "10:30", "11:30")
    [row] = host_client.get(_url(ready_stage), window).context["plan"].proposed_placed
    soon = datetime.datetime.fromisoformat(row.start_iso) - datetime.timedelta(minutes=10)
    monkeypatch.setattr(schedule_changes, "timezone", SimpleNamespace(now=lambda: soon))
    refused = host_client.post(_url(ready_stage), window)
    form = re.search(
        r'<form [^>]*class="inline-actions".*?</form>', refused.content.decode(), re.DOTALL
    )
    carried = dict(re.findall(r'type="hidden" name="(from|until)" value="([^"]*)"', form[0]))

    accepted = host_client.post(
        _url(ready_stage),
        {
            **carried,
            "confirm_blocked": "1",
            "confirm_kinds": refused.context["autoplace_confirm"]["kinds"],
        },
    )

    assert accepted.status_code == 302
    start = Match.objects.get(stage=ready_stage).scheduled_start.astimezone(tz)
    assert start >= opens


@pytest.mark.parametrize(
    ("start", "end", "wrong"),
    [
        pytest.param("11:00", "10:00", "until", id="ends-before-it-starts"),
        pytest.param("soon", "", "from", id="not-a-time"),
    ],
)
def test_a_wrong_time_window_schedules_nothing(host_client, ready_stage, start, end, wrong):
    resp = host_client.post(_url(ready_stage), _window(ready_stage, start, end))

    assert resp.status_code == 200
    assert list(resp.context["plan"].window_form.errors) == [wrong]
    assert not resp.context["plan"].can_run
    assert Match.objects.get(stage=ready_stage).scheduled_start is None
