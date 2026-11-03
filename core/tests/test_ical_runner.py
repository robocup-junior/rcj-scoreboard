"""The periodic runner: which feeds are due, the command and the tick hook (#411)."""

import datetime as dt
import io
import signal

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone

from core import periodic
from core.ical import runner, status
from core.ical.fetch import FetchResult
from core.ical_models import CalendarFeed, CalendarSyncRun
from core.models import EventBlock
from core.tests.factories import TournamentFactory
from core.tests.test_ical_sync import SECRET, ics, one

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def tournament(db):
    """In season: starts in three days."""
    today = timezone.now().date()
    return TournamentFactory(
        is_public=False,
        start_date=today + dt.timedelta(days=3),
        end_date=today + dt.timedelta(days=5),
    )


@pytest.fixture
def source(monkeypatch, tournament):
    class Source:
        calls = []
        body = ics(one(tournament, summary="Photo"))

        def __call__(self, url, etag="", last_modified=""):
            self.calls.append(url)
            return FetchResult(status="ok", body=self.body, host="calendar.example.org")

    source = Source()
    source.calls = []
    monkeypatch.setattr("core.ical.sync.fetch_feed", source)
    return source


def make_feed(tournament, **kwargs):
    return CalendarFeed.objects.create(
        tournament=tournament,
        name=kwargs.pop("name", "Venue"),
        url=SECRET,
        default_kind="info",
        **kwargs,
    )


def test_a_due_feed_is_synced_with_the_scheduled_trigger(tournament, source):
    feed = make_feed(tournament)
    result = runner.run_due()
    assert result.due == [feed.pk] and result.runs[0].trigger == "scheduled"
    assert EventBlock.objects.filter(source=feed).count() == 1
    assert status.runner_alive()


def test_a_feed_is_due_again_only_after_its_interval(tournament, source):
    feed = make_feed(tournament, interval_minutes=60)
    now = timezone.now()
    runner.run_due(now=now)
    assert runner.run_due(now=now + dt.timedelta(minutes=59)).due == []
    assert runner.run_due(now=now + dt.timedelta(minutes=61)).due == [feed.pk]


def test_paused_feeds_are_skipped(tournament, source):
    make_feed(tournament, enabled=False)
    assert runner.run_due().due == [] and source.calls == []


def test_archived_tournaments_are_skipped(tournament, source):
    make_feed(tournament)
    tournament.is_archived = True
    tournament.save()
    assert runner.run_due().due == [] and source.calls == []


def test_only_the_season_around_the_tournament_is_synced(source):
    now = timezone.now()
    today = now.date()
    early = TournamentFactory(
        start_date=today + dt.timedelta(days=15), end_date=today + dt.timedelta(days=17)
    )
    soon = TournamentFactory(
        start_date=today + dt.timedelta(days=13), end_date=today + dt.timedelta(days=15)
    )
    over = TournamentFactory(
        start_date=today - dt.timedelta(days=9), end_date=today - dt.timedelta(days=2)
    )
    just_ended = TournamentFactory(
        start_date=today - dt.timedelta(days=3), end_date=today - dt.timedelta(days=1)
    )
    feeds = {
        name: make_feed(t, name=name)
        for name, t in {
            "early": early,
            "soon": soon,
            "over": over,
            "just_ended": just_ended,
        }.items()
    }
    due = set(runner.run_due(now=now, dry_run=True).due)
    assert due == {feeds["soon"].pk, feeds["just_ended"].pk}


def test_dry_run_lists_and_writes_nothing(tournament, source):
    feed = make_feed(tournament)
    result = runner.run_due(dry_run=True)
    assert result.due == [feed.pk] and result.runs == []
    assert source.calls == [] and CalendarSyncRun.objects.count() == 0 and not status.runner_alive()


def test_a_failing_feed_does_not_stop_the_others(tournament, source, monkeypatch):
    bad = make_feed(tournament, name="a-bad")
    good = make_feed(tournament, name="b-good")
    real = runner.sync.sync_feed

    def flaky(feed_id, **kwargs):
        if feed_id == bad.pk:
            raise RuntimeError("boom " + SECRET)
        return real(feed_id, **kwargs)

    monkeypatch.setattr(runner.sync, "sync_feed", flaky)
    result = runner.run_due()
    assert [r.feed_id for r in result.runs] == [good.pk]


def test_the_pass_budget_stops_starting_new_syncs(tournament, source):
    make_feed(tournament, name="a")
    make_feed(tournament, name="b")
    ticks = iter([0, 0, 1000, 1000, 1000])
    result = runner.run_due(clock=lambda: next(ticks))
    assert len(result.runs) == 1 and result.skipped_budget == 1


# --- the command ---------------------------------------------------------------------------------


def run_command(*args):
    out, err = io.StringIO(), io.StringIO()
    call_command("sync_calendar_feeds", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def test_command_once_syncs_and_reports(tournament, source):
    feed = make_feed(tournament)
    out, _ = run_command("--once")
    assert f"feed={feed.pk} status=ok added=1" in out and SECRET not in out
    assert "Nothing due." in run_command("--once")[0]


def test_command_dry_run(tournament, source):
    feed = make_feed(tournament)
    out, _ = run_command("--dry-run")
    assert f"Would sync 1 feed(s): [{feed.pk}]" in out and source.calls == []


def test_command_feed_syncs_one_feed_now_ignoring_the_interval(tournament, source):
    feed = make_feed(tournament, last_attempt_at=timezone.now())
    out, _ = run_command("--feed", str(feed.pk))
    assert "status=ok" in out
    assert CalendarSyncRun.objects.get().trigger == "command"


def test_command_feed_refuses_an_archived_tournament(tournament, source):
    feed = make_feed(tournament)
    tournament.is_archived = True
    tournament.save()
    assert "Nothing due." in run_command("--feed", str(feed.pk))[0] and source.calls == []


def test_the_loop_stops_cleanly_on_sigterm(tournament, source, monkeypatch):
    """The loop runs a pass, sleeps in one-second steps and returns once SIGTERM arrives."""
    from core.management.commands import sync_calendar_feeds as command

    make_feed(tournament)
    handlers = {}
    monkeypatch.setattr(command.signal, "signal", lambda sig, fn: handlers.update({sig: fn}))

    def sleep(seconds):
        handlers[signal.SIGTERM](signal.SIGTERM, None)  # SIGTERM arrives during the wait

    monkeypatch.setattr(command.time, "sleep", sleep)
    out = io.StringIO()
    call_command("sync_calendar_feeds", "--every", "30", stdout=out)
    assert "status=ok" in out.getvalue() and len(source.calls) == 1
    assert signal.SIGTERM in handlers and signal.SIGINT in handlers


# --- the tick hook --------------------------------------------------------------------------------


def test_run_tick_calls_the_ical_task(tournament, source):
    make_feed(tournament)
    assert periodic.run_tick() == ["ical: 1 feed(s) synced"]


def test_a_task_that_raises_does_not_stop_the_others(monkeypatch):
    calls = []
    monkeypatch.setattr("core.ical.runner.tick", lambda now: calls.append("ical") or "ical ran")

    def boom(now):
        raise RuntimeError("no")

    monkeypatch.setattr(
        "core.periodic.import_string", lambda path: {"x": boom, "y": runner.tick}[path]
    )
    assert periodic.run_tick(tasks=("x", "y")) == ["ical ran"]
    assert calls == ["ical"]


def test_runner_status_goes_stale(tournament):
    now = timezone.now()
    status.beat(now - dt.timedelta(minutes=30))
    assert not status.runner_alive(now)
    status.beat(now - dt.timedelta(minutes=5))
    assert status.runner_alive(now)
