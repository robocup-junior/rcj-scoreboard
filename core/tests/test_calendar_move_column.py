"""P-C12: move matches to another table as the regular gesture (the old plan page is gone)."""

import json

import pytest
from django.urls import reverse

from soccer.models import FieldAvailability, Match
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25
from tests.calendar_tokens import displayed_tokens, with_tokens

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(tournament):
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


@pytest.fixture
def tables(tournament):
    return (
        open_field(tournament, name="Table 1", short_name="T1"),
        open_field(tournament, name="Table 3", short_name="T3"),
    )


def on(stage, field, hour, minute=0, **kwargs):
    return scheduled_match(
        stage, start=at(stage.league.tournament, hour, minute), field=field, **kwargs
    )


def move(client, tournament, **body):
    url = reverse("tournament:calendar_move_column", kwargs={"slug": tournament.slug})
    return client.post(
        url,
        json.dumps(with_tokens(body, client, url)),
        content_type="application/json",
    )


def local(tournament, hour):
    return at(tournament, hour).strftime("%Y-%m-%dT%H:%M")


def test_drag_selected_matches_to_another_column_keeps_their_times(
    host_client, tournament, stage, tables
):
    broken, spare = tables
    a, b = on(stage, broken, 10), on(stage, broken, 10, 25)
    preview = move(
        host_client, tournament, matches=[a.pk, b.pk], target=spare.pk, preview=True
    ).json()
    assert preview["applied"] is False and len(preview["moved"]) == 2
    assert Match.objects.get(pk=a.pk).field == broken  # a preview changes nothing
    done = move(host_client, tournament, matches=[a.pk, b.pk], target=spare.pk).json()
    assert done["applied"] and len(done["moved"]) == 2
    a.refresh_from_db()
    assert a.field == spare and a.scheduled_start == at(tournament, 10)


def test_a_broken_table_moves_everything_left_on_it_from_a_time_on(
    host_client, tournament, stage, tables
):
    broken, spare = tables
    early, late = on(stage, broken, 9), on(stage, broken, 11)
    data = move(
        host_client,
        tournament,
        source=broken.pk,
        target=spare.pk,
        since=local(tournament, 10),
        availability="none",
    ).json()
    assert [r["id"] for r in data["moved"]] == [late.pk]
    assert Match.objects.get(pk=early.pk).field == broken


def test_the_hours_tick_moves_the_tables_hours_too(host_client, tournament, stage, tables):
    broken, spare = tables
    on(stage, broken, 11)
    move(
        host_client,
        tournament,
        source=broken.pk,
        target=spare.pk,
        since=local(tournament, 10),
        availability="move",
    )
    assert FieldAvailability.objects.filter(field=spare).exists()


def test_a_table_out_moves_every_match_or_none(host_client, tournament, stage, tables):
    # SSC-073: one match that cannot go to the spare keeps all of them on the broken table.
    broken, spare = tables
    clash, fine = on(stage, broken, 10), on(stage, broken, 11)
    on(stage, spare, 10)  # the spare is busy at 10:00
    body = dict(source=broken.pk, target=spare.pk, since=local(tournament, 10), availability="swap")
    data = move(host_client, tournament, **body).json()
    assert data["ok"] and data["applied"] is False
    assert [r["id"] for r in data["refused"]] == [clash.pk]
    assert {Match.objects.get(pk=m.pk).field for m in (clash, fine)} == {broken}


def test_every_status_is_listed(host_client, tournament, stage, tables):
    broken, spare = tables
    ok = on(stage, broken, 10)
    clash = on(stage, spare, 10)  # the spare table is busy then: refused
    data = move(host_client, tournament, matches=[ok.pk], target=spare.pk, preview=True).json()
    assert data["refused"] and data["refused"][0]["id"] == ok.pk and not data["moved"]
    assert clash.field == spare


def test_matches_of_other_leagues_are_refused_for_a_caller_who_may_not_edit_them(
    client, schedule_viewer_for, tournament, stage, tables
):
    broken, spare = tables
    match = on(stage, broken, 10)
    client = schedule_viewer_for(tournament)
    data = move(client, tournament, matches=[match.pk], target=spare.pk).json()
    assert data["refused"] and "may not change" in data["refused"][0]["messages"][0]
    assert Match.objects.get(pk=match.pk).field == broken


def test_bad_requests(host_client, tournament, stage, tables):
    broken, _ = tables
    assert move(host_client, tournament, matches=[1]).status_code == 400
    assert (
        move(
            host_client, tournament, source=broken.pk, target=broken.pk, since=local(tournament, 10)
        ).status_code
        == 400
    )
    assert (
        move(
            host_client, tournament, source=broken.pk, target=999999, since=local(tournament, 10)
        ).status_code
        == 400
    )


def test_painting_a_table_closed_reports_where_the_stranded_matches_begin(
    host_client, tournament, stage, tables
):
    broken, _ = tables
    on(stage, broken, 11)
    from core.calendar.availability import digest

    day = tournament.start_date.isoformat()
    response = host_client.post(
        reverse("tournament:calendar_paint", kwargs={"slug": tournament.slug}),
        {
            "fields": [broken.pk],
            "dates": [day],
            "start": "10:00",
            "end": "18:00",
            "mode": "unavailable",
            "digests": json.dumps({str(broken.pk): digest(list(broken.availability.all()))}),
        },
        HTTP_ACCEPT="application/json",
    )
    data = response.json()
    assert data["ok"] and data["stranded"] == 1
    assert data["stranded_from"][str(broken.pk)] == {"count": 1, "since": f"{day}T11:00"}


# --- P-C12b: one dialog, one tick -------------------------------------------------------------


def test_move_hours_one_moves_the_matches_and_the_hours_in_one_post(
    host_client, tournament, stage, tables
):
    broken, spare = tables
    late = on(stage, broken, 11)
    body = {"source": broken.pk, "target": spare.pk, "since": local(tournament, 10)}
    done = move(host_client, tournament, move_hours=1, **body).json()
    assert [r["id"] for r in done["moved"]] == [late.pk]
    assert any("Hours moved" in line for line in done["availability"])
    assert FieldAvailability.objects.filter(field=spare).exists()


def test_without_the_tick_only_the_matches_move(host_client, tournament, stage, tables):
    broken, spare = tables
    late = on(stage, broken, 11)
    before = FieldAvailability.objects.filter(field=spare).count()
    body = {"source": broken.pk, "target": spare.pk, "since": local(tournament, 10)}
    done = move(host_client, tournament, move_hours=0, **body).json()
    assert [r["id"] for r in done["moved"]] == [late.pk] and not done["availability"]
    assert FieldAvailability.objects.filter(field=spare).count() == before
    assert Match.objects.get(pk=late.pk).field == spare


def test_table_out_with_a_cancelled_match_later_on_it_is_not_stale(
    host_client, host, tournament, stage, tables
):
    """The calendar does not show a cancelled match, so the page holds no token for it; the move
    does not touch it either, so it must not be asked for (review RA-B1)."""
    broken, spare = tables
    late = on(stage, broken, 11)
    gone = on(stage, broken, 12)
    gone.status = Match.Status.CANCELLED
    gone.save()
    tokens = displayed_tokens(host, tournament)
    assert f"match:{gone.pk}" not in tokens
    response = host_client.post(
        reverse("tournament:calendar_move_column", kwargs={"slug": tournament.slug}),
        json.dumps(
            {
                "source": broken.pk,
                "target": spare.pk,
                "since": local(tournament, 10),
                "availability": "none",
                "tokens": tokens,
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 200, response.json()
    late.refresh_from_db()
    assert late.field == spare


def test_a_stale_token_is_refused_with_409_and_nothing_moves(
    host_client, tournament, stage, tables
):
    broken, spare = tables
    a = on(stage, broken, 10)
    url = reverse("tournament:calendar_move_column", kwargs={"slug": tournament.slug})
    body = with_tokens({"matches": [a.pk], "target": spare.pk}, host_client, url)
    Match.objects.filter(pk=a.pk).update(version=a.version + 1)  # someone else saved it meanwhile

    response = host_client.post(url, json.dumps(body), content_type="application/json")

    assert response.status_code == 409
    assert response.json()["stale"] is True
    a.refresh_from_db()
    assert a.field_id == broken.pk
