"""A team withdrawn from a running Swiss stage (#314).

Organizers decide what happens to its open matches; they no longer hold up the next round
(ST-036).
"""

import pytest
from django.urls import reverse

from core.models import StageEntry
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.swiss import previous_round_status
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import make_soccer_stage, report_match
from soccer.views.swiss import build_next_round_plan

pytestmark = pytest.mark.django_db


def _swiss(league, n=4, rounds=3):
    stage, _entries = make_soccer_stage(
        STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds, league=league
    )
    return stage


def _regular(stage, index):
    return list(
        Match.objects.filter(stage=stage, stage_round__index=index, is_bye=False).order_by(
            "sequence"
        )
    )


def _teams_in(stage, index):
    return {
        team_id
        for m in Match.objects.filter(stage=stage, stage_round__index=index)
        for team_id in (m.home_team_id, m.away_team_id)
        if team_id
    }


def _url(stage, name, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk, **extra})


def _row(plan, label):
    [row] = [p for p in plan.preconditions if p.label == label]
    return row


def test_a_withdrawn_teams_open_match_is_the_organizers_decision_and_never_holds_up_the_next_round(
    host_client, league
):
    stage = _swiss(league, 6)
    generate_fixtures(stage)
    open_match, *others = _regular(stage, 1)
    report_match(others[0], 2, 1)
    # An active team's open match still blocks the next round.
    status = previous_round_status(stage, 2)
    assert (status.state, status.outstanding) == ("incomplete", 2)
    assert _row(build_next_round_plan(stage), "Previous round complete").status == "fail"
    with pytest.raises(FixtureGenerationError, match="unplayed"):
        generate_fixtures(stage)
    for match in others[1:]:
        report_match(match, 2, 1)

    # The withdraw page lists the open matches with links to reschedule.
    entry = stage.entries.get(team=open_match.home_team)
    page = host_client.get(_url(stage, "tournament:entry_withdraw", eid=entry.pk)).content.decode()
    slug = stage.league.tournament.slug
    assert "has 1 open match:" in page
    assert reverse("soccer:match_edit", kwargs={"slug": slug, "number": open_match.number}) in page
    assert reverse("tournament:calendar", kwargs={"slug": slug}) in page

    # Withdrawing changes none of the team's matches.
    before = (
        open_match.status,
        open_match.home_team_id,
        open_match.away_team_id,
        open_match.scheduled_start,
    )
    host_client.post(_url(stage, "tournament:entry_withdraw", eid=entry.pk))
    entry.refresh_from_db()
    open_match.refresh_from_db()
    assert entry.status == StageEntry.Status.WITHDRAWN
    assert (
        open_match.status,
        open_match.home_team_id,
        open_match.away_team_id,
        open_match.scheduled_start,
    ) == before

    # Its open match does not block the next round.
    status = previous_round_status(stage, 2)
    assert (status.state, status.outstanding, status.withdrawn_open) == ("ok", 0, 1)
    row = _row(build_next_round_plan(stage), "Previous round complete")
    assert row.status == "ok"
    assert "1 match of withdrawn teams in round 1 is still open" in row.detail
    generate_fixtures(stage)
    active = stage.entries.exclude(status=StageEntry.Status.WITHDRAWN)
    assert _teams_in(stage, 2) == set(active.values_list("team_id", flat=True))
    assert Match.objects.filter(stage=stage, stage_round__index=2, is_bye=True).count() == 1
    open_match.refresh_from_db()
    assert open_match.status == Match.Status.SCHEDULED  # still the organizers' decision

    # The urgent to-do stays after the next round until the match is decided.
    def withdrawn_items():
        ctx = TodoContext.load(
            league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
        )
        return [i for i in league_todo(league, ctx=ctx) if i.step == "withdrawn_matches"]

    [item] = withdrawn_items()
    assert item.title.startswith(f"{entry.team.name} withdrew: 1 open match")
    report_match(open_match, 0, 3)  # decided: forfeited
    assert not withdrawn_items()
