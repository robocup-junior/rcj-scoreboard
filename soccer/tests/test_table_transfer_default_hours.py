"""Calendar hour transfers preserve live defaults and make moved source days explicitly closed."""

import datetime as dt
import json

import pytest
from django.urls import reverse

from core.calendar.hours import TournamentHours, effective_windows
from core.tests.factories import FieldFactory
from soccer.models import FieldAvailability, FieldHoursDay
from soccer.tests.scheduling_helpers import at, scheduled_match, slot_25
from tests.calendar_tokens import with_tokens

pytestmark = pytest.mark.django_db


@pytest.fixture
def fields(tournament, league):
    tournament.end_date = tournament.start_date + dt.timedelta(days=2)
    tournament.day_starts_at, tournament.day_ends_at = dt.time(9), dt.time(18)
    tournament.save()
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()
    return FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)


def post_move(client, tournament, source, target, *, mode="move", since=None, preview=False):
    url = reverse("tournament:calendar_move_column", kwargs={"slug": tournament.slug})
    return client.post(
        url,
        json.dumps(
            with_tokens(
                {
                    "source": source.pk,
                    "target": target.pk,
                    "since": (since or at(tournament, 14)).strftime("%Y-%m-%dT%H:%M"),
                    "availability": mode,
                    "preview": preview,
                },
                client,
                url,
            )
        ),
        content_type="application/json",
    )


def window(field, day, start, end):
    return FieldAvailability.objects.create(
        field=field, date=day, starts_at=dt.time(start), ends_at=dt.time(end)
    )


@pytest.mark.parametrize("mode", ["move", "copy"])
def test_target_keeps_default_hours_around_transferred_piece_and_existing_matches(
    host_client, tournament, stage, fields, mode
):
    source, target = fields
    day = tournament.start_date
    window(source, day, 14, 17)
    early = scheduled_match(stage, field=target, start=at(tournament, 10))
    late = scheduled_match(stage, field=target, start=at(tournament, 17, 30))
    incoming = scheduled_match(stage, field=source, start=at(tournament, 14))
    assert not TournamentHours(tournament).decided(target, day)
    response = post_move(host_client, tournament, source, target, mode=mode)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["moved"]] == [incoming.pk]
    assert effective_windows(target, day) == [(dt.time(9), dt.time(18))]
    for match, start in ((early, at(tournament, 10)), (late, at(tournament, 17, 30))):
        match.refresh_from_db()
        assert match.field == target and match.scheduled_start == start


@pytest.mark.parametrize("painted_first_day", [False, True])
def test_move_closes_later_default_source_days_and_preserves_pre_cutover_hours(
    host_client, tournament, stage, fields, painted_first_day
):
    source, target = fields
    first, second = tournament.start_date, tournament.start_date + dt.timedelta(days=1)
    if painted_first_day:
        window(source, first, 9, 10)
        FieldHoursDay.objects.create(field=source, date=first)
    earlier = scheduled_match(stage, field=source, start=at(tournament, 9))
    later = scheduled_match(stage, field=source, start=at(tournament, 10) + dt.timedelta(days=1))
    assert not TournamentHours(tournament).decided(source, second)
    response = post_move(host_client, tournament, source, target)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["moved"]] == [later.pk]
    assert effective_windows(source, first) == [
        (dt.time(9), dt.time(10 if painted_first_day else 14))
    ]
    for day in (second, tournament.end_date):
        assert effective_windows(source, day) == []
        assert FieldHoursDay.objects.filter(field=source, date=day).exists()
    earlier.refresh_from_db()
    assert earlier.field == source and earlier.scheduled_start == at(tournament, 9)


def test_copy_transfers_default_source_hours_without_deciding_or_changing_source(
    host_client, tournament, fields
):
    source, target = fields
    days = [tournament.start_date + dt.timedelta(days=i) for i in range(3)]
    for day in days:
        FieldHoursDay.objects.create(field=target, date=day)
    response = post_move(host_client, tournament, source, target, mode="copy")
    assert response.status_code == 200
    assert effective_windows(target, days[0]) == [(dt.time(14), dt.time(18))]
    for day in days[1:]:
        assert effective_windows(target, day) == [(dt.time(9), dt.time(18))]
    assert not source.availability.exists() and not source.hours_days.exists()
    assert all(effective_windows(source, day) == [(dt.time(9), dt.time(18))] for day in days)


def test_days_before_the_cutover_remain_undecided_live_defaults(host_client, tournament, fields):
    source, target = fields
    first = tournament.start_date
    response = post_move(
        host_client, tournament, source, target, since=at(tournament, 14) + dt.timedelta(days=1)
    )
    assert response.status_code == 200
    assert effective_windows(source, first) == [(dt.time(9), dt.time(18))]
    assert not source.availability.filter(date=first).exists()
    assert not source.hours_days.filter(date=first).exists()
    assert effective_windows(source, tournament.end_date) == []


def test_decided_target_windows_are_unioned_and_copy_retains_stored_source(
    host_client, tournament, fields
):
    source, target = fields
    day = tournament.start_date
    original = window(source, day, 14, 17)
    window(target, day, 9, 12)
    response = post_move(host_client, tournament, source, target, mode="copy")
    assert response.status_code == 200
    assert effective_windows(target, day) == [(dt.time(9), dt.time(12)), (dt.time(14), dt.time(17))]
    original.refresh_from_db()
    assert (original.starts_at, original.ends_at) == (dt.time(14), dt.time(17))
    assert not source.hours_days.exists()


def test_preview_rolls_back_hours_decisions_and_match_moves(host_client, tournament, stage, fields):
    source, target = fields
    match = scheduled_match(stage, field=source, start=at(tournament, 14))
    response = post_move(host_client, tournament, source, target, preview=True)
    assert response.status_code == 200
    assert response.json()["availability"]
    assert [r["id"] for r in response.json()["moved"]] == [match.pk]
    match.refresh_from_db()
    assert match.field == source
    assert not FieldAvailability.objects.filter(field__in=fields).exists()
    assert not FieldHoursDay.objects.filter(field__in=fields).exists()


def test_none_mode_and_unprivileged_caller_do_not_decide_default_days(
    host_client, client, scorer, tournament, fields
):
    source, target = fields
    response = post_move(host_client, tournament, source, target, mode="none")
    assert response.status_code == 200 and not response.json()["availability"]
    client.force_login(scorer)
    response = post_move(client, tournament, source, target)
    assert response.status_code == 200 and not response.json()["availability"]
    assert not FieldAvailability.objects.filter(field__in=fields).exists()
    assert not FieldHoursDay.objects.filter(field__in=fields).exists()


def test_transfer_with_missing_match_token_is_refused(host_client, tournament, stage, fields):
    source, target = fields
    match = scheduled_match(stage, field=source, start=at(tournament, 14))
    url = reverse("tournament:calendar_move_column", kwargs={"slug": tournament.slug})
    response = host_client.post(
        url,
        json.dumps(
            {
                "source": source.pk,
                "target": target.pk,
                "since": at(tournament, 14).strftime("%Y-%m-%dT%H:%M"),
                "availability": "move",
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 409
    match.refresh_from_db()
    assert match.field == source
