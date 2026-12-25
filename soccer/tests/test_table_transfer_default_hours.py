"""Calendar hour transfers preserve live defaults and make moved source days explicitly closed."""

import datetime as dt

import pytest

from core.calendar.hours import TournamentHours
from core.tests.factories import FieldFactory
from core.tests.hours_helpers import effective_windows
from soccer.models import FieldAvailability, FieldHoursDay
from soccer.tests.scheduling_helpers import at, scheduled_match, slot_25
from tests.facets import scenario
from tests.helpers import change, post_json, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def fields(tournament, league):
    change(
        tournament,
        end_date=tournament.start_date + dt.timedelta(days=2),
        day_starts_at=dt.time(9),
        day_ends_at=dt.time(18),
    )
    slot_25(tournament)
    return FieldFactory(tournament=tournament), FieldFactory(tournament=tournament)


def post_move(client, tournament, source, target, *, move_hours=True, since=None, preview=False):
    data = {
        "source": source.pk,
        "target": target.pk,
        "since": (since or at(tournament, 14)).strftime("%Y-%m-%dT%H:%M"),
        "move_hours": move_hours,
        "preview": preview,
    }
    return post_json(client, url("calendar_move_column", tournament), data, tokens=True)


def window(field, day, start, end):
    return FieldAvailability.objects.create(
        field=field, date=day, starts_at=dt.time(start), ends_at=dt.time(end)
    )


def facet_target_keeps_default_hours_around_transferred_piece_and_existing_matches(
    host_client, tournament, stage, fields
):
    source, target = fields
    day = tournament.start_date
    window(source, day, 14, 17)
    early = scheduled_match(stage, field=target, start=at(tournament, 10))
    late = scheduled_match(stage, field=target, start=at(tournament, 17, 30))
    incoming = scheduled_match(stage, field=source, start=at(tournament, 14))
    assert not TournamentHours(tournament).decided(target, day)
    response = post_move(host_client, tournament, source, target)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["moved"]] == [incoming.pk]
    assert effective_windows(target, day) == [(dt.time(9), dt.time(18))]
    for match, start in ((early, at(tournament, 10)), (late, at(tournament, 17, 30))):
        match.refresh_from_db()
        assert match.field == target and match.scheduled_start == start


@pytest.mark.parametrize("painted_first_day", [False, True])
def facet_move_closes_later_default_source_days_and_preserves_pre_cutover_hours(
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


def facet_days_before_the_cutover_remain_undecided_live_defaults(host_client, tournament, fields):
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


def facet_preview_rolls_back_hours_decisions_and_match_moves(
    host_client, tournament, stage, fields
):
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


def facet_not_moving_hours_and_unprivileged_caller_do_not_decide_default_days(
    host_client, scorer, tournament, fields
):
    source, target = fields
    response = post_move(host_client, tournament, source, target, move_hours=False)
    assert response.status_code == 200 and not response.json()["availability"]
    host_client.force_login(scorer)
    response = post_move(host_client, tournament, source, target)
    assert response.status_code == 200 and not response.json()["availability"]
    assert not FieldAvailability.objects.filter(field__in=fields).exists()
    assert not FieldHoursDay.objects.filter(field__in=fields).exists()


def facet_transfer_with_missing_match_token_is_refused(host_client, tournament, stage, fields):
    source, target = fields
    match = scheduled_match(stage, field=source, start=at(tournament, 14))
    response = post_json(
        host_client,
        url("calendar_move_column", tournament),
        {
            "source": source.pk,
            "target": target.pk,
            "since": at(tournament, 14).strftime("%Y-%m-%dT%H:%M"),
            "move_hours": True,
        },
    )
    assert response.status_code == 409
    match.refresh_from_db()
    assert match.field == source


test_table_transfer_default_hours = scenario("host_client", "stage", "scorer", "fields")
