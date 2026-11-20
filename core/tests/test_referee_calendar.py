"""P-C9: the referee calendar: filters, count blocks, painting, the shift pop-up."""

import datetime
import json
import zoneinfo

import pytest
from django.urls import reverse

from core import referee_calendar as rc
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from soccer.models import MatchReferee, Referee, RefereeAvailability, RefereeLeagueEligibility
from soccer.tests.factories import MatchFactory, RefereeFactory, StageFactory

pytestmark = pytest.mark.django_db


def local(tournament, hour, minute=0, day=0):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return datetime.datetime.combine(
        tournament.start_date + datetime.timedelta(days=day), datetime.time(hour, minute), tzinfo=tz
    )


def window(tournament, referee, start, end, day=0):
    return RefereeAvailability.objects.create(
        referee=referee,
        starts_at=local(tournament, *start, day=day),
        ends_at=local(tournament, *end, day=day),
    )


def page(tournament, **query):
    return reverse("tournament:calendar_referees", kwargs={"slug": tournament.slug}) + (
        "?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else ""
    )


def data_of(response):
    import re

    raw = re.search(
        r'<script id="cal-data" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    return json.loads(raw.group(1))


@pytest.fixture
def refs(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SE")
    other = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SL")
    anna = RefereeFactory(
        tournament=tournament,
        person__first_name="Anna",
        person__last_name="Berg",
        experience_level="4.5",
    )
    jonas = RefereeFactory(
        tournament=tournament,
        person__first_name="Jonas",
        person__last_name="Mayer",
        experience_level="1.0",
    )
    RefereeLeagueEligibility.objects.create(referee=anna, league=league)
    RefereeLeagueEligibility.objects.create(referee=jonas, league=other)
    window(tournament, anna, (8, 0), (13, 0))
    window(tournament, jonas, (8, 0), (12, 0))
    return {"league": league, "other": other, "anna": anna, "jonas": jonas}


def test_filters_league_experience_and_name(tournament, refs):
    names = lambda **kw: {r.person.first_name for r in rc.filter_referees(tournament, **kw)}  # noqa: E731
    assert names() == {"Anna", "Jonas"}
    assert names(league_ids=[refs["league"].pk]) == {"Anna"}
    assert names(experience="very") == {"Anna"}
    assert names(q="jon") == {"Jonas"}
    assert names(only=[refs["jonas"].pk]) == {"Jonas"}


def test_the_count_blocks_equal_the_window_edges(tournament, refs):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    referees = rc.filter_referees(tournament)
    blocks = rc.availability_blocks(referees, tournament.start_date, tz)
    spans = [(b["start"], b["end"], b["count"]) for b in blocks]
    assert spans == [(0, 480, 0), (480, 720, 2), (720, 780, 1), (780, 1440, 0)]
    assert sorted(blocks[1]["names"]) == ["Anna Berg", "Jonas Mayer"]


def test_a_referee_on_a_shift_still_counts(tournament, refs):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    referees = rc.filter_referees(tournament)
    blocks = rc.availability_blocks(
        referees, tournament.start_date, tz, on_shift={refs["anna"].pk: [(600, 630)]}
    )
    block = next(b for b in blocks if b["start"] <= 600 < b["end"])
    assert block["count"] == 2 and block["on_shift"] == ["Anna Berg"]


def test_paint_cuts_and_joins_minutes():
    assert rc.paint_day([(480, 780)], 660, 720, "unavailable") == [(480, 660), (720, 780)]
    assert rc.paint_day([(480, 600)], 600, 660, "available") == [(480, 660)]
    assert rc.paint_day([], 600, 660, "available") == [(600, 660)]
    with pytest.raises(ValueError):
        rc.paint_day([], 700, 600, "available")


def test_the_page_has_one_column_per_referee_and_the_paint_url(host_client, tournament, refs):
    response = host_client.get(page(tournament))
    assert response.status_code == 200
    data = data_of(response)
    assert {t["name"] for t in data["tables"]} == {"Anna Berg", "Jonas Mayer"}
    assert data["personMode"] and data["urls"]["paint"].endswith("/calendar/referees/paint/")
    assert response.content.decode().count('id="cal-app"') == 1
    only = data_of(host_client.get(page(tournament, referee=refs["jonas"].pk)))
    assert [t["name"] for t in only["tables"]] == ["Jonas Mayer"]


def test_the_count_mode_draws_blocks_in_one_column(host_client, tournament, refs):
    data = data_of(host_client.get(page(tournament, mode="count", experience="very")))
    assert [t["name"] for t in data["tables"]] == ["Available"] and data["matches"] == []
    first_day = tournament.start_date.isoformat()
    blocks = [e for e in data["events"] if e["segments"][0]["day"] == first_day]
    assert {e["name"] for e in blocks} == {"0", "1"}


def paint(client, tournament, referees, **extra):
    digests = {str(r.pk): rc.digest(Referee.objects.get(pk=r.pk)) for r in referees}
    body = {
        "fields": [r.pk for r in referees],
        "dates": [tournament.start_date.isoformat()],
        "start": "10:00",
        "end": "11:00",
        "mode": "unavailable",
        "digests": json.dumps(digests),
        **extra,
    }
    return client.post(
        reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        body,
        HTTP_ACCEPT="application/json",
    )


def test_painting_not_available_splits_the_window_and_undo_puts_it_back(
    host_client, tournament, refs
):
    response = paint(host_client, tournament, [refs["anna"]])
    assert response.status_code == 200 and response.json()["ok"]
    rows = list(RefereeAvailability.objects.filter(referee=refs["anna"]).order_by("starts_at"))
    assert [(r.starts_at, r.ends_at) for r in rows] == [
        (local(tournament, 8), local(tournament, 10)),
        (local(tournament, 11), local(tournament, 13)),
    ]
    undo = response.json()["undo"]
    back = host_client.post(
        reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        {
            "fields": undo["fields"],
            "mode": "restore",
            "digests": undo["digests"],
            "snapshot": undo["snapshot"],
            "dates": [tournament.start_date.isoformat()],
        },
        HTTP_ACCEPT="application/json",
    )
    assert back.status_code == 200
    rows = list(RefereeAvailability.objects.filter(referee=refs["anna"]).order_by("starts_at"))
    assert [(r.starts_at, r.ends_at) for r in rows] == [
        (local(tournament, 8), local(tournament, 13))
    ]


def test_painting_available_extends_hours(host_client, tournament, refs):
    paint(host_client, tournament, [refs["jonas"]], mode="available", start="12:00", end="14:00")
    rows = RefereeAvailability.objects.filter(referee=refs["jonas"])
    assert [(r.starts_at, r.ends_at) for r in rows] == [
        (local(tournament, 8), local(tournament, 14))
    ]


def test_a_window_across_midnight_keeps_its_other_day(host_client, tournament, refs):
    if tournament.end_date == tournament.start_date:
        pytest.skip("a one-day tournament")
    RefereeAvailability.objects.all().delete()
    RefereeAvailability.objects.create(
        referee=refs["anna"], starts_at=local(tournament, 22), ends_at=local(tournament, 2, day=1)
    )
    paint(host_client, tournament, [refs["anna"]], start="23:00", end="23:30")
    spans = sorted(
        (r.starts_at, r.ends_at) for r in RefereeAvailability.objects.filter(referee=refs["anna"])
    )
    assert spans[0] == (local(tournament, 22), local(tournament, 23))
    assert spans[-1][1] == local(tournament, 2, day=1)


def test_painting_over_a_shift_asks_then_unassigns_or_keeps(host_client, tournament, refs):
    stage = StageFactory(league=refs["league"])
    team_a, team_b = TeamFactory(league=refs["league"]), TeamFactory(league=refs["league"])
    match = MatchFactory(stage=stage, home_team=team_a, away_team=team_b)
    match.scheduled_start = local(tournament, 10, 20)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    asked = paint(host_client, tournament, [refs["anna"]])
    assert asked.status_code == 409 and asked.json()["assigned"][0]["referee"] == "Anna Berg"
    assert RefereeAvailability.objects.filter(referee=refs["anna"]).count() == 1  # nothing changed
    kept = paint(host_client, tournament, [refs["anna"]], keep="1")
    assert kept.status_code == 200 and kept.json()["stranded"] == 1
    assert MatchReferee.objects.filter(referee=refs["anna"]).exists()
    # Back to available, then paint again and unassign.
    paint(host_client, tournament, [refs["anna"]], mode="available", start="08:00", end="13:00")
    gone = paint(host_client, tournament, [refs["anna"]], unassign="1")
    assert (
        gone.status_code == 200 and not MatchReferee.objects.filter(referee=refs["anna"]).exists()
    )


def test_a_stale_page_and_a_foreign_referee_are_refused(host_client, tournament, refs):
    stale = host_client.post(
        reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        {
            "fields": [refs["anna"].pk],
            "dates": [tournament.start_date.isoformat()],
            "start": "10:00",
            "end": "11:00",
            "mode": "unavailable",
            "digests": json.dumps({str(refs["anna"].pk): "old"}),
        },
        HTTP_ACCEPT="application/json",
    )
    assert stale.status_code == 409
    other = RefereeFactory()
    assert paint(host_client, tournament, [other]).status_code == 404


def test_the_referees_list_and_page_point_to_the_calendar(host_client, tournament, refs):
    listing = host_client.get(
        reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Referee calendar" in listing
    detail = host_client.get(
        reverse(
            "tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": refs["anna"].pk}
        )
    ).content.decode()
    assert "Show on the referee calendar" in detail and "Add a window" not in detail


# --- P-C9b: the leftovers -------------------------------------------------------------------


def test_league_and_name_are_pick_lists_and_the_swap_markers_are_gone(
    host_client, tournament, refs
):
    html = host_client.get(page(tournament)).content.decode()
    assert html.count("data-pl-popover") == 2
    assert 'name="league"' in html and 'name="referee"' in html
    assert "Anna Berg" in html and "Jonas Mayer" in html
    # Leagues only (no discipline or team rows), and the names are grouped by league.
    league_part = html.split('id="ref-league"')[1].split('id="ref-name"')[0]
    assert "(SE)" in league_part and "(SL)" in league_part and "data-pl-group" not in league_part
    name_part = html.split('id="ref-name"')[1]
    assert name_part.count("data-pl-group") >= 2  # SE and SL
    import subprocess

    out = subprocess.run(
        ["git", "grep", "-n", "SWAP", "--", "templates/calendar/referees.html"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.stdout.strip() == ""


def test_referee_presets_the_name_pick_list_and_several_are_allowed(host_client, tournament, refs):
    response = host_client.get(page(tournament, referee=refs["jonas"].pk))
    html = response.content.decode()
    assert [t["name"] for t in data_of(response)["tables"]] == ["Jonas Mayer"]
    jonas_row = html.split('id="ref-name"')[1].split(f'value="{refs["jonas"].pk}"')[1][:80]
    assert "checked" in jonas_row
    both = host_client.get(
        f"{page(tournament)}?referee={refs['jonas'].pk}&referee={refs['anna'].pk}"
    )
    assert {t["name"] for t in data_of(both)["tables"]} == {"Anna Berg", "Jonas Mayer"}
    assert {
        t["name"]
        for t in data_of(host_client.get(page(tournament, league=refs["league"].pk)))["tables"]
    } == {"Anna Berg"}


def test_hovering_a_count_block_lists_who_is_available_and_who_is_on_a_shift(
    host_client, tournament, refs
):
    stage = StageFactory(league=refs["league"])
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=refs["league"]),
        away_team=TeamFactory(league=refs["league"]),
    )
    match.scheduled_start = local(tournament, 9, 0)
    match.field = FieldFactory(tournament=tournament)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    data = data_of(host_client.get(page(tournament, mode="count")))
    first = tournament.start_date.isoformat()
    labels = [e["kindLabel"] for e in data["events"] if e["segments"][0]["day"] == first]
    assert "2 available · 1 on a shift: Anna Berg" in labels
    assert "1 available" in labels  # 12:00-13:00: only Anna


def test_clicking_a_count_block_opens_per_referee_filtered_to_those_referees(
    host_client, tournament, refs
):
    data = data_of(host_client.get(page(tournament, mode="count", league=refs["league"].pk)))
    first = tournament.start_date.isoformat()
    block = next(e for e in data["events"] if e["segments"][0]["day"] == first and e["name"] == "1")
    assert f"mode=per&league={refs['league'].pk}" in block["url"]
    assert block["url"].endswith(f"&referee={refs['anna'].pk}")
    followed = host_client.get(block["url"])
    assert [t["name"] for t in data_of(followed)["tables"]] == ["Anna Berg"]
    assert data_of(followed)["mode"] == "per"


def test_a_kept_shift_shows_the_existing_availability_warning(host_client, tournament, refs):
    stage = StageFactory(league=refs["league"])
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=refs["league"]),
        away_team=TeamFactory(league=refs["league"]),
    )
    match.scheduled_start = local(tournament, 10, 20)
    match.field = FieldFactory(tournament=tournament)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    shift = lambda: next(  # noqa: E731
        m
        for m in data_of(host_client.get(page(tournament)))["matches"]
        if m["table"] == refs["anna"].pk
    )
    assert shift()["problem"] == ""
    assert paint(host_client, tournament, [refs["anna"]], keep="1").status_code == 200
    from soccer import warnings

    assert shift()["problem"] == warnings.sentence(warnings.REFEREE_OVERLAP, referee="Anna Berg")
    assert "cannot take this match at this time" in shift()["problem"]
