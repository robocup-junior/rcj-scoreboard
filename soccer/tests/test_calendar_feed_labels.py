"""The Calendar's matches: planned knockout rows read "Winner SF1" (not the stored "Winner of
IR#2:SF1"), and the tray (Matches without a time) gets a Rounds pick list of the rounds the
caller schedules."""

import re

import pytest
from django.urls import reverse

from core.calendar.component import round_groups
from core.tests.factories import StageFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field

pytestmark = pytest.mark.django_db


def calendar_data(client, tournament):
    return client.get(reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})).json()


def calendar_page(client, tournament):
    response = client.get(reverse("tournament:calendar", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    return response.content.decode()


def knockout(tournament, league):
    stage = StageFactory(league=league, name="Finals", stage_type=STAGE_TYPE_SINGLE_ELIM)
    semis = [MatchFactory(stage=stage, scheduled_start=None) for _ in range(2)]
    return stage, semis


def _planned_knockout_rows_on_the_calendar_read_winner_sf1(host_client, tournament, knockout):
    stage, (sf1, sf2) = knockout
    planned = dict(
        stage=stage,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {sf1.code}",
        away_placeholder=f"Winner of {sf2.code}",
    )
    unplaced = MatchFactory(scheduled_start=None, **planned)
    placed = MatchFactory(
        scheduled_start=at(tournament, 14), field=open_field(tournament), **planned
    )
    sf1_short = sf1.code.split(":")[-1]
    sf2_short = sf2.code.split(":")[-1]

    data = calendar_data(host_client, tournament)
    by_id = {m["id"]: m for m in data["matches"] + data["unplaced"]}

    for match in (unplaced, placed):
        row = by_id[match.pk]
        assert (row["home"], row["away"]) == (f"Winner {sf1_short}", f"Winner {sf2_short}")
    assert by_id[unplaced.pk]["day"] is None  # it waits in the tray, with the same words


def _the_tray_has_a_rounds_pick_list_grouped_by_league(host_client, tournament, stage, knockout):
    finals, _ = knockout
    MatchFactory(stage=stage, scheduled_start=None)

    html = calendar_page(host_client, tournament)

    tray = html[html.index("data-tray ") :]
    rounds = tray[tray.index('id="cal2-rounds"') : tray.index("</details>")]
    assert "Infrared (IR)" in rounds  # the league heading
    values = re.findall(r'name="rounds" value="([^"]+)"', rounds)
    assert values == [f"s{finals.pk}", f"s{stage.pk}"]  # "IR Finals" before "IR Round 1"
    assert ">IR Finals<" in rounds and ">IR Round 1<" in rounds


def _rounds_are_those_the_caller_moves_in_natural_order():
    league = {"id": 1, "name": "Infrared", "abbrev": "IR"}

    def item(key, label, edit=True, day=None):
        return {"league": 1, "groupKey": key, "group": label, "edit": edit, "day": day}

    data = {
        "leagues": [league, {"id": 2, "name": "Other", "abbrev": "OT"}],
        "matches": [
            item("r10", "IR Swiss R10", day="2026-12-10"),
            item("ro", "IR Read only", edit=False),
        ],
        "unplaced": [item("r2", "IR Swiss R2"), item("r10", "IR Swiss R10")],
    }

    ((heading, options),) = round_groups(data)  # no group for a league without rounds

    assert heading == "Infrared (IR)"
    assert options == [("r2", "IR Swiss R2"), ("r10", "IR Swiss R10")]


def test_calendar_feed_labels(host_client, tournament, stage, league, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _rounds_are_those_the_caller_moves_in_natural_order,
            Group(
                "knockout",
                [
                    _planned_knockout_rows_on_the_calendar_read_winner_sf1,
                    _the_tray_has_a_rounds_pick_list_grouped_by_league,
                ],
            ),
        ],
        host_client=host_client,
        host=host,
        tournament=tournament,
        stage=stage,
        league=league,
        lazy={"knockout": knockout},
    )
