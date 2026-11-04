"""R12: move the remaining matches of a broken table to another one, keeping their times."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import FieldFactory, UserFactory, make_event_block
from soccer.models import FieldAvailability, Match
from soccer.table_swap import (
    MOVED,
    NEEDS_CONFIRM,
    REFUSED,
    TableSwapError,
    remaining_matches,
    run_swap,
)
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(tournament):
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


@pytest.fixture
def tables(tournament):
    broken = open_field(tournament, name="Table 1", short_name="T1")
    spare = open_field(tournament, name="Table 3", short_name="T3")
    return broken, spare


def _on(stage, field, hour, minute=0, **kwargs):
    return scheduled_match(
        stage, start=at(stage.league.tournament, hour, minute), field=field, **kwargs
    )


def _swap(tournament, source, target, hour=10, **kwargs):
    return run_swap(tournament, source, target, at(tournament, hour), **kwargs)


def test_only_unplayed_matches_from_the_time_on_move_and_times_stay(tournament, stage, tables):
    broken, spare = tables
    before = _on(stage, broken, 9)
    first = _on(stage, broken, 10)
    second = _on(stage, broken, 10, 25)
    played = _on(stage, broken, 11, status=Match.Status.CANCELLED)
    elsewhere = _on(stage, spare, 11)
    plan = _swap(tournament, broken, spare, apply=True)
    assert [r.match.pk for r in plan.moved] == [first.pk, second.pk]
    for match, field, start in (
        (before, broken, at(tournament, 9)),
        (first, spare, at(tournament, 10)),
        (second, spare, at(tournament, 10, 25)),
        (played, broken, at(tournament, 11)),
        (elsewhere, spare, at(tournament, 11)),
    ):
        match.refresh_from_db()
        assert (match.field, match.scheduled_start) == (field, start)
    assert plan.applied


def test_preview_changes_nothing_but_judges_as_applying_would(tournament, stage, tables):
    broken, spare = tables
    match = _on(stage, broken, 10)
    plan = _swap(tournament, broken, spare, apply=False)
    assert [r.status for r in plan.rows] == [MOVED]
    match.refresh_from_db()
    assert match.field == broken
    assert not plan.applied
    # Availability is rolled back too.
    assert FieldAvailability.objects.filter(field=broken).count() == 1


def test_a_hard_conflict_on_the_new_table_refuses_that_match_only(tournament, stage, tables):
    broken, spare = tables
    clash = _on(stage, broken, 10)
    fine = _on(stage, broken, 10, 50)
    blocker = _on(stage, spare, 10)  # the spare is busy at 10:00
    plan = _swap(tournament, broken, spare, apply=True)
    by_pk = {r.match.pk: r for r in plan.rows}
    assert by_pk[clash.pk].status == REFUSED
    assert by_pk[fine.pk].status == MOVED
    clash.refresh_from_db(), fine.refresh_from_db(), blocker.refresh_from_db()
    assert clash.field == broken and fine.field == spare and blocker.field == spare


def test_a_closed_new_table_asks_unless_the_playing_times_come_along(tournament, stage):
    # Q3 (2026-11-05): a table outside its playing times is a red confirmation, not a refusal.
    broken = open_field(tournament, name="Table 1", short_name="T1")
    closed = open_field(
        tournament, name="Table 3", short_name="T3", start=datetime.time(14), end=datetime.time(15)
    )
    match = _on(stage, broken, 10)
    plan = _swap(tournament, broken, closed, mode="none", apply=False)
    assert plan.rows[0].status == NEEDS_CONFIRM
    plan = _swap(tournament, broken, closed, mode="move", apply=True)
    assert plan.rows[0].status == MOVED
    match.refresh_from_db()
    assert match.field == closed


def test_move_takes_the_playing_times_from_the_cut_over_and_copy_keeps_them(tournament, stage):
    broken = open_field(
        tournament, name="Table 1", short_name="T1", start=datetime.time(9), end=datetime.time(12)
    )
    spare = open_field(
        tournament, name="Table 3", short_name="T3", start=datetime.time(13), end=datetime.time(14)
    )
    _on(stage, broken, 10)
    plan = _swap(tournament, broken, spare, mode="move", apply=True)
    assert plan.availability
    day = tournament.start_date
    windows = lambda f: sorted(  # noqa: E731
        (w.starts_at, w.ends_at) for w in FieldAvailability.objects.filter(field=f, date=day)
    )
    assert windows(broken) == [(datetime.time(9), datetime.time(10))]
    assert windows(spare) == [
        (datetime.time(10), datetime.time(12)),
        (datetime.time(13), datetime.time(14)),
    ]

    other_broken = open_field(tournament, name="Table 5", short_name="T5")
    other_spare = open_field(
        tournament, name="Table 7", short_name="T7", start=datetime.time(13), end=datetime.time(14)
    )
    _on(stage, other_broken, 10)
    _swap(tournament, other_broken, other_spare, mode="copy", apply=True)
    assert windows(other_broken) == [(datetime.time(9), datetime.time(12))]
    assert (datetime.time(10), datetime.time(12)) in windows(other_spare)


def test_move_also_closes_later_days_of_the_broken_table(tournament, stage):
    broken = open_field(tournament, name="Table 1", short_name="T1")
    spare = open_field(tournament, name="Table 3", short_name="T3")
    next_day = tournament.start_date + datetime.timedelta(days=1)
    FieldAvailability.objects.create(
        field=broken, date=next_day, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )
    _swap(tournament, broken, spare, mode="move", apply=True)
    assert not FieldAvailability.objects.filter(field=broken, date=next_day).exists()
    assert FieldAvailability.objects.filter(field=spare, date=next_day).exists()


def test_a_soft_warning_needs_the_hosts_confirmation_per_match(tournament, stage, tables):
    broken, spare = tables
    warned = _on(stage, broken, 10)
    make_event_block(
        tournament=tournament,
        name="Avoid",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(10, 25),
        kind="soft",
    )
    plan = _swap(tournament, broken, spare, apply=True)
    assert plan.rows[0].status == NEEDS_CONFIRM
    warned.refresh_from_db()
    assert warned.field == broken
    plan = _swap(tournament, broken, spare, apply=True, confirm_pks=[warned.pk])
    assert plan.rows[0].status == MOVED
    warned.refresh_from_db()
    assert warned.field == spare
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(warned.pk)).latest(
        "timestamp"
    )
    assert "confirmed_soft_block" in entry.changes


def test_every_move_and_the_swap_itself_are_audit_logged(tournament, stage, tables, host):
    broken, spare = tables
    match = _on(stage, broken, 10)
    _swap(tournament, broken, spare, apply=True, actor=host)
    entries = LogEntry.objects.filter(
        content_type__model="match", object_pk=str(match.pk)
    ).order_by("timestamp")
    assert entries.last().actor == host
    summary = LogEntry.objects.filter(content_type__model="field", object_pk=str(broken.pk)).latest(
        "timestamp"
    )
    assert "table_swap" in summary.changes
    assert "Table 3" in str(summary.changes["table_swap"])
    assert FieldAvailability.objects.filter(field=spare).count() == 1
    assert LogEntry.objects.filter(content_type__model="fieldavailability", actor=host).exists()


def test_a_moved_match_keeps_its_slot_length_and_status_and_only_its_table_changes(
    tournament, stage, tables
):
    broken, spare = tables
    match = _on(stage, broken, 10, duration=datetime.timedelta(minutes=20))
    version = match.version
    _swap(tournament, broken, spare, apply=True)
    match.refresh_from_db()
    assert match.version == version + 1
    assert match.duration == datetime.timedelta(minutes=20)
    assert match.status == Match.Status.SCHEDULED


def test_an_archived_tournament_refuses(tournament, stage, tables):
    broken, spare = tables
    match = _on(stage, broken, 10)
    tournament.is_archived = True
    tournament.save()
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, spare, apply=True)
    match.refresh_from_db()
    assert match.field == broken


def test_bad_requests(tournament, stage, tables):
    broken, spare = tables
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, broken)
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, spare, mode="teleport")
    foreign = FieldFactory()
    with pytest.raises(TableSwapError):
        _swap(tournament, broken, foreign)
    with pytest.raises(TableSwapError):
        run_swap(tournament, broken, spare, datetime.datetime(2030, 1, 1, 9, 0))


def test_matches_of_leagues_the_caller_may_not_edit_are_refused(tournament, stage, tables):
    broken, spare = tables
    match = _on(stage, broken, 10)
    plan = _swap(tournament, broken, spare, apply=True, allowed=lambda m: False)
    assert plan.rows[0].status == REFUSED
    match.refresh_from_db()
    assert match.field == broken


def test_remaining_matches_skip_byes_and_cancelled(tournament, stage, tables):
    broken, _spare = tables
    _on(stage, broken, 10, status=Match.Status.CANCELLED)
    keep = _on(stage, broken, 10, 25)
    assert [m.pk for m in remaining_matches(tournament, broken, at(tournament, 9))] == [keep.pk]


# --- the page ------------------------------------------------------------------------------


def _url(tournament):
    return reverse("soccer:table_swap", kwargs={"slug": tournament.slug})


def _post(tournament, broken, spare, **extra):
    return {
        "source": broken.pk,
        "target": spare.pk,
        "since": at(tournament, 10).strftime("%Y-%m-%dT%H:%M"),
        "availability": "move",
        **extra,
    }


def test_page_preview_then_apply(client, tournament, stage, tables, host):
    broken, spare = tables
    match = _on(stage, broken, 10)
    client.force_login(host)
    assert client.get(_url(tournament) + f"?source={broken.pk}").status_code == 200
    preview = client.post(_url(tournament), _post(tournament, broken, spare, action="preview"))
    html = preview.content.decode()
    assert "Will move to Table 3" in html and match.code in html
    match.refresh_from_db()
    assert match.field == broken
    response = client.post(_url(tournament), _post(tournament, broken, spare, action="apply"))
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.field == spare


def test_page_asks_per_match_and_leaves_unconfirmed_ones(client, tournament, stage, tables, host):
    broken, spare = tables
    asked = _on(stage, broken, 10)
    make_event_block(
        tournament=tournament,
        name="Avoid",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(10, 25),
        kind="soft",
    )
    client.force_login(host)
    html = client.post(
        _url(tournament), _post(tournament, broken, spare, action="preview")
    ).content.decode()
    assert "Needs your confirmation" in html and "Move anyway" in html
    client.post(_url(tournament), _post(tournament, broken, spare, action="apply"))
    asked.refresh_from_db()
    assert asked.field == broken
    client.post(
        _url(tournament), _post(tournament, broken, spare, action="apply", confirm=asked.pk)
    )
    asked.refresh_from_db()
    assert asked.field == spare


def test_page_is_for_schedule_editors_only(client, tournament, stage, tables):
    broken, spare = tables
    _on(stage, broken, 10)
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="scorekeeper")
    client.force_login(user)
    assert client.get(_url(tournament)).status_code in (403, 404)
    assert client.post(
        _url(tournament), _post(tournament, broken, spare, action="apply")
    ).status_code in (403, 404)


def test_page_on_an_archived_tournament_is_locked(client, tournament, stage, tables, host):
    broken, spare = tables
    match = _on(stage, broken, 10)
    tournament.is_archived = True
    tournament.save()
    client.force_login(host)
    response = client.post(_url(tournament), _post(tournament, broken, spare, action="apply"))
    assert response.status_code == 423
    match.refresh_from_db()
    assert match.field == broken


def test_page_rejects_the_same_table_twice(client, tournament, tables, host):
    broken, _ = tables
    client.force_login(host)
    response = client.post(_url(tournament), _post(tournament, broken, broken, action="preview"))
    assert response.status_code == 400


def test_a_swap_keeps_visibility_and_notifications_follow_the_published_match(
    tournament, stage, tables
):
    """The swap is an ordinary schedule change: a published match stays published and its new
    table reaches the notification items; an internal match stays internal and out of them."""
    from core.notifications.items import soccer_team_items
    from core.visibility import Visibility

    broken, spare = tables
    published = _on(stage, broken, 10, visibility=Visibility.PUBLISHED)
    internal = _on(stage, broken, 11, visibility=Visibility.INTERNAL)
    before = {item.key: item.fp["field"] for item in soccer_team_items(tournament)}
    assert before and set(before.values()) == {broken.name}

    plan = _swap(tournament, broken, spare, apply=True)

    assert {r.match.pk for r in plan.moved} == {published.pk, internal.pk}
    published.refresh_from_db()
    internal.refresh_from_db()
    assert published.field == spare and published.visibility == Visibility.PUBLISHED
    assert internal.field == spare and internal.visibility == Visibility.INTERNAL
    after = {item.key: item.fp["field"] for item in soccer_team_items(tournament)}
    assert set(after) == set(before)
    assert set(after.values()) == {spare.name}
    assert all(not key.startswith(f"soccer.match:{internal.pk}:") for key in after)
