"""Tests for RefereeForm and RefereeAvailabilityForm (referee host UI)."""

import datetime
import zoneinfo

import pytest
from django.utils import timezone as dj_timezone

from core.forms.referee import RefereeAvailabilityForm, RefereeForm
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import RefereeAvailability, RefereeLeagueEligibility
from soccer.tests.factories import (
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# RefereeForm — basic save + tournament pinning
# ---------------------------------------------------------------------------


def test_referee_form_saves_with_tournament_pinned():
    t = TournamentFactory()
    form = RefereeForm(
        data={"first_name": "Ada", "last_name": "Lovelace", "active": True},
        tournament=t,
    )
    assert form.is_valid(), form.errors
    referee = form.save()
    assert referee.tournament_id == t.pk


def test_referee_form_leagues_queryset_scoped_to_tournament():
    t = TournamentFactory()
    in_league = LeagueFactory(tournament=t, abbrev="IR")
    other = LeagueFactory()  # different tournament
    form = RefereeForm(tournament=t)
    pks = set(form.fields["leagues"].queryset.values_list("pk", flat=True))
    assert in_league.pk in pks
    assert other.pk not in pks


def test_referee_form_initial_leagues_reflect_existing_eligibility():
    t = TournamentFactory()
    league = LeagueFactory(tournament=t, abbrev="IR")
    referee = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    form = RefereeForm(instance=referee, tournament=t)
    assert list(form.fields["leagues"].initial) == [league.pk]


def test_sync_eligibility_creates_missing_rows():
    t = TournamentFactory()
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    form = RefereeForm(
        data={
            "first_name": "Ada",
            "last_name": "Lovelace",
            "active": True,
            "leagues": [ir.pk, vis.pk],
        },
        tournament=t,
    )
    assert form.is_valid(), form.errors
    referee = form.save()
    form.sync_eligibility(referee)
    assert set(
        RefereeLeagueEligibility.objects.filter(referee=referee).values_list("league_id", flat=True)
    ) == {ir.pk, vis.pk}


def test_sync_eligibility_removes_deselected_rows():
    t = TournamentFactory()
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    referee = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    form = RefereeForm(
        data={
            "first_name": referee.first_name,
            "last_name": referee.last_name,
            "active": True,
            "leagues": [ir.pk],  # vis deselected
        },
        instance=referee,
        tournament=t,
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    assert list(
        RefereeLeagueEligibility.objects.filter(referee=referee).values_list("league_id", flat=True)
    ) == [ir.pk]


# ---------------------------------------------------------------------------
# RefereeAvailabilityForm — date/time trio -> aware datetimes
# ---------------------------------------------------------------------------


def test_availability_form_combines_date_time_into_aware_datetimes():
    t = TournamentFactory(timezone="Europe/Bratislava")
    referee = RefereeFactory(tournament=t)
    form = RefereeAvailabilityForm(
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        referee=referee,
    )
    assert form.is_valid(), form.errors
    window = form.save()
    tz = zoneinfo.ZoneInfo(t.timezone)
    expected_start = datetime.datetime.combine(t.start_date, datetime.time(9, 0), tzinfo=tz)
    assert window.starts_at == expected_start
    assert not dj_timezone.is_naive(window.starts_at)
    # Stored as an absolute instant.
    assert window.starts_at.utcoffset() == expected_start.utcoffset()


def test_availability_form_inside_range_is_valid():
    t = TournamentFactory()
    referee = RefereeFactory(tournament=t)
    form = RefereeAvailabilityForm(
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        referee=referee,
    )
    assert form.is_valid(), form.errors


def test_availability_form_fully_outside_range_is_invalid():
    """RefereeAvailability.clean() rejects a window entirely outside the
    tournament date range; combining the trio onto the instance lets that
    model error surface as a form error instead of a save-time crash.
    (This differs from venue availability, whose model permits it.)"""
    t = TournamentFactory()
    referee = RefereeFactory(tournament=t)
    outside = t.end_date + datetime.timedelta(days=5)
    form = RefereeAvailabilityForm(
        data={
            "date": outside.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
        referee=referee,
    )
    assert not form.is_valid()
    assert any("date range" in " ".join(errs) for errs in form.errors.values())


def test_availability_form_rejects_ends_not_after_start():
    t = TournamentFactory()
    referee = RefereeFactory(tournament=t)
    form = RefereeAvailabilityForm(
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "12:00",
            "ends_at": "12:00",
        },
        referee=referee,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors


def test_availability_form_edit_populates_date_time_from_stored_instant():
    t = TournamentFactory(timezone="Europe/Bratislava")
    referee = RefereeFactory(tournament=t)
    tz = zoneinfo.ZoneInfo(t.timezone)
    window = RefereeAvailability.objects.create(
        referee=referee,
        starts_at=datetime.datetime.combine(t.start_date, datetime.time(8, 0), tzinfo=tz),
        ends_at=datetime.datetime.combine(t.start_date, datetime.time(10, 30), tzinfo=tz),
    )
    form = RefereeAvailabilityForm(instance=window, referee=referee)
    assert form.initial["date"] == t.start_date
    assert form.initial["starts_at"] == datetime.time(8, 0)
    assert form.initial["ends_at"] == datetime.time(10, 30)


def test_sync_eligibility_is_idempotent():
    """Re-running sync with the same selection must not create duplicate
    rows or raise (the create side is race-safe via get_or_create)."""
    t = TournamentFactory()
    ir = LeagueFactory(tournament=t, abbrev="IR")
    referee = RefereeFactory(tournament=t)
    form = RefereeForm(
        data={"first_name": "Ada", "last_name": "Lovelace", "active": True, "leagues": [ir.pk]},
        instance=referee,
        tournament=t,
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    form.sync_eligibility(referee)  # second call must be a no-op, not an error
    assert RefereeLeagueEligibility.objects.filter(referee=referee, league=ir).count() == 1


def test_availability_form_multi_day_window_is_valid_and_round_trips():
    """An overnight/multi-day window (end_date after the start date) is now
    representable: end is combined with end_date, compared as a datetime, and
    editing it back preserves the end date rather than truncating to start."""
    t = TournamentFactory(timezone="Europe/Bratislava")
    referee = RefereeFactory(tournament=t)
    next_day = t.start_date + datetime.timedelta(days=1)
    # only valid if the tournament spans both days
    if next_day > t.end_date:
        pytest.skip("tournament too short for a multi-day window")
    form = RefereeAvailabilityForm(
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "22:00",
            "end_date": next_day.isoformat(),
            "ends_at": "02:00",  # earlier clock time, but next day
        },
        referee=referee,
    )
    assert form.is_valid(), form.errors
    window = form.save()
    tz = zoneinfo.ZoneInfo(t.timezone)
    assert window.starts_at.astimezone(tz).date() == t.start_date
    assert window.ends_at.astimezone(tz).date() == next_day
    # Editing it back populates end_date and does not truncate.
    edit = RefereeAvailabilityForm(instance=window, referee=referee)
    assert edit.initial["date"] == t.start_date
    assert edit.initial["end_date"] == next_day
    assert edit.initial["ends_at"] == datetime.time(2, 0)


def test_availability_form_same_day_end_before_start_still_rejected():
    """Without an end_date (same-day), an end time at/`before the start is
    still rejected — the datetime comparison collapses to a same-day check."""
    t = TournamentFactory()
    referee = RefereeFactory(tournament=t)
    form = RefereeAvailabilityForm(
        data={"date": t.start_date.isoformat(), "starts_at": "12:00", "ends_at": "12:00"},
        referee=referee,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors
