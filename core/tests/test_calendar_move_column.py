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


_pairs = iter(range(1, 100))


def pair(tournament):
    """Two open tables nothing else is on: the broken one and the spare."""
    n = next(_pairs)
    return (
        open_field(tournament, name=f"Table {n}a", short_name=f"A{n}"),
        open_field(tournament, name=f"Table {n}b", short_name=f"B{n}"),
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


def test_moving_matches_to_another_column(
    host_client, schedule_viewer_for, host, tournament, stage
):
    # Drag selected matches to another column: they keep their times; a preview changes nothing.
    broken, spare = pair(tournament)
    a, b = on(stage, broken, 10), on(stage, broken, 10, 25)
    preview = move(
        host_client, tournament, matches=[a.pk, b.pk], target=spare.pk, preview=True
    ).json()
    assert preview["applied"] is False and len(preview["moved"]) == 2
    assert Match.objects.get(pk=a.pk).field == broken
    done = move(host_client, tournament, matches=[a.pk, b.pk], target=spare.pk).json()
    assert done["applied"] and len(done["moved"]) == 2
    a.refresh_from_db()
    assert a.field == spare and a.scheduled_start == at(tournament, 10)

    # Every status is listed: a match the busy spare cannot take is refused in the preview.
    broken, spare = pair(tournament)
    ok = on(stage, broken, 10)
    on(stage, spare, 10)
    data = move(host_client, tournament, matches=[ok.pk], target=spare.pk, preview=True).json()
    assert data["refused"] and data["refused"][0]["id"] == ok.pk and not data["moved"]

    # A broken table moves everything left on it from a time on.
    broken, spare = pair(tournament)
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

    # A table out moves every match or none (SSC-073): one that cannot go keeps all of them.
    broken, spare = pair(tournament)
    clash = on(stage, broken, 10)
    on(stage, broken, 11)
    on(stage, spare, 10)  # the spare is busy at 10:00
    body = dict(source=broken.pk, target=spare.pk, since=local(tournament, 10))
    data = move(host_client, tournament, **body).json()
    assert data["ok"] and data["applied"] is False
    assert [r["id"] for r in data["refused"]] == [clash.pk]

    # One dialog, one tick: the hours move with the matches in one post, or stay without it.
    broken, spare = pair(tournament)
    late = on(stage, broken, 11)
    hours = FieldAvailability.objects.filter(field=spare).count()
    body = {"source": broken.pk, "target": spare.pk, "since": local(tournament, 10)}
    done = move(host_client, tournament, move_hours=0, **body).json()
    assert [r["id"] for r in done["moved"]] == [late.pk] and not done["availability"]
    assert FieldAvailability.objects.filter(field=spare).count() == hours
    assert Match.objects.get(pk=late.pk).field == spare
    broken, spare = pair(tournament)
    late = on(stage, broken, 11)
    body = {"source": broken.pk, "target": spare.pk, "since": local(tournament, 10)}
    done = move(host_client, tournament, move_hours=1, **body).json()
    assert [r["id"] for r in done["moved"]] == [late.pk]
    assert any("Hours moved" in line for line in done["availability"])
    assert FieldAvailability.objects.filter(field=spare).exists()

    # A cancelled match later on the table is not stale: the calendar does not show it, so the
    # page holds no token for it, and the move does not touch it (review RA-B1).
    broken, spare = pair(tournament)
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

    # A stale token is refused with 409 and nothing moves.
    broken, spare = pair(tournament)
    a = on(stage, broken, 10)
    url = reverse("tournament:calendar_move_column", kwargs={"slug": tournament.slug})
    body = with_tokens({"matches": [a.pk], "target": spare.pk}, host_client, url)
    Match.objects.filter(pk=a.pk).update(version=a.version + 1)  # someone saved it meanwhile
    response = host_client.post(url, json.dumps(body), content_type="application/json")
    assert response.status_code == 409
    assert response.json()["stale"] is True
    a.refresh_from_db()
    assert a.field_id == broken.pk

    # Matches of other leagues are refused for a caller who may not edit them.
    broken, spare = pair(tournament)
    match = on(stage, broken, 10)
    data = move(
        schedule_viewer_for(tournament), tournament, matches=[match.pk], target=spare.pk
    ).json()
    assert data["refused"] and "may not change" in data["refused"][0]["messages"][0]
    assert Match.objects.get(pk=match.pk).field == broken

    # Bad requests.
    assert move(host_client, tournament, matches=[1]).status_code == 400
    for target in (broken.pk, 999999):
        since = local(tournament, 10)
        assert (
            move(host_client, tournament, source=broken.pk, target=target, since=since).status_code
            == 400
        )


def test_painting_a_table_closed_reports_where_the_stranded_matches_begin(
    host_client, tournament, stage
):
    broken, _ = pair(tournament)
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
