"""D-W-29: the dashboard is an overview. Settings shortcuts point at their proper place."""

import datetime as dt
import re

import pytest
from django.utils import timezone

from core.models import TodoDismissal
from core.publish.state import set_published
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, tournament_todo
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    make_event_block,
)
from soccer.tests.factories import MatchFactory
from tests.helpers import change, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _dashboard(client, tournament):
    response = client.get(url("dashboard", tournament))
    assert response.status_code == 200
    return response.content.decode()


def test_the_host_dashboard_is_an_overview_with_shortcuts_to_their_proper_place(
    host_client, tournament
):
    """D-W-29. One tournament with a league, a catigoal feed, a match without a time and six
    published events, read from the host's dashboard (one slow page, twice: open and folded
    to-do card), then its settings, delete and archive pages."""
    change(tournament, external_ref={"catigoal": {"slug": "RCJ-TEST"}})
    stage = StageFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 1}})
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 2}})
    MatchFactory(stage=stage)  # a match without a time: a needed to-do
    day = (timezone.now() + dt.timedelta(days=2)).date()
    events = [
        make_event_block(
            tournament=tournament,
            kind="ceremony",
            name=f"Item {hour}",
            date=day,
            starts_at=dt.time(hour, 0),
            ends_at=dt.time(hour, 30),
        )
        for hour in range(8, 14)
    ]
    set_published(events, "publish")
    first = events[0]
    first.starts_at += dt.timedelta(hours=8)
    first.ends_at += dt.timedelta(hours=8)
    first.save(update_fields=["starts_at", "ends_at"])

    html = _dashboard(host_client, tournament)
    # Visibility is a shortcut to edit; archive and delete are not on the dashboard.
    edit = url("edit", tournament)
    assert "data-visibility-strip" in html and "Make public" in html
    assert f'href="{edit}">Edit settings</a>' in html
    archive = url("archive", tournament)
    delete = url("delete", tournament)
    assert archive not in html and delete not in html
    # The to-do card is open while something is needed.
    todo = html.split('id="todo-dashboard"')[1]
    assert re.search(r'<details class="panel card-block" id="todo-all"[^>]*? open>', todo)
    assert "needed</span>" in todo.split("</summary>")[0]
    # The catigoal refresh says what it replaces.
    assert "Times, fields and teams of 2 imported matches that are still scheduled" in html
    assert "0 played or closed imported matches and 1 match added here are not touched" in html
    # The calendar card shows the first five events in published order.
    names = re.findall(r'<div class="event-name">([^<]+) <span', html)
    assert names == [f"Item {hour}" for hour in range(8, 13)]
    assert "1 more on the calendar." in html

    # A to-do card with nothing needed is folded.
    grouped = tournament_todo(TodoContext.load(tournament, staff=StaffSnapshot(everything=True)))
    items = [item for league_items in grouped.values() for item in league_items]
    needed = [item for item in items if item.required]
    assert needed and len(needed) < len(items)  # something optional stays
    for item in needed:  # dismissed: no longer open, so nothing needed is left
        TodoDismissal.objects.create(tournament=tournament, key=item.key)
    card = (
        _dashboard(host_client, tournament).split('id="todo-dashboard"')[1].split("</details>")[0]
    )
    opening = re.search(r'<details class="panel card-block" id="todo-all"[^>]*>', card).group(0)
    assert not opening.endswith(" open>")
    assert "needed</span>" not in card.split("</summary>")[0]
