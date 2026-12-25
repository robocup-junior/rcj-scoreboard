"""SSC-065, CA-057: a match's Schedule link opens the calendar with the match selected, on its
day and in view; the match panel sets its Important value and schedules it automatically, and a
conflict shows in the panel's notice with "Schedule it anyway" inside it."""

import datetime as dt
import re
import zoneinfo

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import FieldFactory, TeamFactory
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.tests.factories import MatchFactory
from tests.browser.picklist import pick

SELECTED = re.compile(r"\bsel\b")


def _at(tournament, day, hour):
    return dt.datetime.combine(
        tournament.start_date + dt.timedelta(days=day),
        dt.time(hour),
        tzinfo=zoneinfo.ZoneInfo(tournament.timezone),
    )


def _old_url(match):
    return reverse(
        "soccer:match_schedule",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
    )


@pytest.mark.console_errors_ok("the confirmation's first answer is a 409 the panel shows")
def test_schedule_automatically_asks_in_the_notice_which_goes_with_a_change_or_schedules_anyway(
    host_page, smoke, monkeypatch
):
    page = host_page
    t = smoke.tournament
    field = FieldFactory(tournament=t, name="Table Q")
    match = MatchFactory(
        stage=smoke.stage,
        home_team=TeamFactory(league=smoke.league),
        away_team=TeamFactory(league=smoke.league),
        scheduled_start=None,
        field=None,
        duration=dt.timedelta(minutes=30),
    )
    start = _at(t, 0, 10)
    asked = []

    def resolve_match(match, *, version, actor=None, confirmed_kinds=frozenset()):
        """The scheduler found 10:00 on Table Q, which is short notice: it asks first."""
        asked.append(set(confirmed_kinds))
        if registry.SHORT_NOTICE not in confirmed_kinds:
            raise ScheduleChangeError(
                ["Starts in less than 30 minutes from now."],
                needs_confirm=True,
                confirm_kinds={registry.SHORT_NOTICE},
                level=registry.AMBER,
                proposed_placement=type(
                    "Placement", (), {"start": start, "field": field, "assignments": []}
                )(),
            )
        return change_schedule(
            [ScheduleChange(match, version, start, field)],
            actor=actor,
            confirmed_kinds={registry.OFF_GRID},
        )

    monkeypatch.setattr("soccer.calendar.mover.resolve_match", resolve_match)
    page.goto(_old_url(match))

    # A match without a time is selected in Matches without a time.
    expect(page.locator(f'[data-tray-list] [data-key="match:{match.pk}"]')).to_have_class(SELECTED)
    panel = page.locator("[data-match-panel]")
    notice = panel.locator("[data-mp-notice]")
    schedule = panel.get_by_role("button", name="Schedule automatically")

    # Stage: a confirmation belongs to the match at the version it was asked for; a change to
    # the match (here its Important value) drops the notice and its confirmation.
    schedule.click()
    expect(notice).to_be_visible()
    pick(panel.locator("[data-mp-importance]"), "Important")
    expect(page.locator("[data-toast]")).to_contain_text("Important is Important")
    expect(notice).to_be_hidden()
    match.refresh_from_db()
    assert match.scheduled_start is None and asked == [set()]
    # the calendar re-read the match after the change: its token is fresh
    page.wait_for_function(
        "(id) => RCJCalendar.data().unplaced.some((m) => m.id === id && m.version >= 1)",
        arg=match.pk,
    )

    # Stage: the notice proposes, and Schedule it anyway inside it schedules.
    schedule.click()
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("Proposed:")
    expect(notice).to_contain_text("Table Q")
    expect(notice).to_contain_text("less than 30 minutes")
    anyway = notice.get_by_role("button", name="Schedule it anyway")
    expect(anyway).to_be_visible()
    match.refresh_from_db()
    assert match.scheduled_start is None

    anyway.click()
    expect(page.locator("[data-toast]")).to_contain_text("automatically")
    expect(notice).to_be_hidden()
    match.refresh_from_db()
    assert match.scheduled_start == start and match.field == field
    assert asked == [set(), set(), {registry.SHORT_NOTICE}]


def test_schedule_opens_the_calendar_on_the_match_which_sets_its_importance_and_moves_off_an_outside_day(
    host_page, smoke, monkeypatch
):
    page = host_page
    t = smoke.tournament
    field = FieldFactory(tournament=t, name="Table X")
    after = (t.end_date - t.start_date).days + 2
    match = MatchFactory(
        stage=smoke.stage,
        home_team=TeamFactory(league=smoke.league),
        away_team=TeamFactory(league=smoke.league),
        field=field,
        scheduled_start=_at(t, after, 10),
        duration=dt.timedelta(minutes=30),
    )
    outside = (t.start_date + dt.timedelta(days=after)).isoformat()
    start = _at(t, 0, 10)

    def resolve_match(match, *, version, actor=None, confirmed_kinds=frozenset()):
        return change_schedule(
            [ScheduleChange(match, version, start, field)],
            actor=actor,
            confirmed_kinds={registry.OFF_GRID},
        )

    monkeypatch.setattr("soccer.calendar.mover.resolve_match", resolve_match)
    page.goto(_old_url(match))
    card = page.locator(f'[data-key="match:{match.pk}"]')
    expect(card).to_have_class(SELECTED)
    expect(card).to_have_class(re.compile(r"\boutside\b"))
    expect(card).to_be_in_viewport()
    expect(page.locator(".cal2-dtitle.outside")).to_contain_text("outside the tournament dates")
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    panel = page.locator("[data-match-panel]")
    expect(panel.locator("[data-mp-title]")).to_contain_text(match.code)

    # Stage Important value: the panel sets it.
    pick(panel.locator("[data-mp-importance]"), "Important")
    expect(page.locator("[data-toast]")).to_contain_text("Important is Important")
    match.refresh_from_db()
    assert match.importance_override == 0.8
    # the calendar re-read the match after the change: its token is fresh
    page.wait_for_function(
        "(id) => RCJCalendar.data().matches.some((m) => m.id === id && m.version >= 1)",
        arg=match.pk,
    )

    # Stage: the outside day goes from the calendar and its day list once nothing is on it; the
    # calendar then shows the match's new day, not an empty grid.
    panel.get_by_role("button", name="Schedule automatically").click()
    expect(page.locator("[data-toast]")).to_contain_text("automatically")
    expect(card).to_be_visible()
    expect(card).not_to_have_class(re.compile(r"\boutside\b"))
    expect(page.locator(".cal2-dtitle.outside")).to_have_count(0)
    expect(page.locator(f'[data-day-select] input[value="{outside}"]')).to_have_count(0)
    # The refreshed Day list still moves the calendar.
    last = t.end_date.isoformat()
    pick(page.locator("[data-day-select]"), value=last)
    expect(page.locator(f'.cal2-dbody[data-day="{last}"]')).to_be_visible()
    expect(page).to_have_url(re.compile(rf"[?&]day={last}(&|$)"))
