"""A team withdrawn from a running Swiss stage (#314).

Organizers decide what happens to its open matches; they no longer hold up the next round
(ST-036).
"""

import pytest
from django.urls import reverse

from core.models import StageEntry
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from soccer.fixtures import FixtureGenerationError, generate_swiss_round, previous_round_status
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import make_soccer_stage, report_match
from soccer.views.swiss import build_next_round_plan

pytestmark = pytest.mark.django_db


def _swiss(league, n=4, rounds=3):
    stage, _entries = make_soccer_stage(
        STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds, league=league
    )
    return stage


def _withdraw(entry):
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save(update_fields=["status"])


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


def _no_show_in_round_1(league, n=6):
    """Round 1 paired, every match reported but the no-show's, and the no-show withdrawn."""
    stage = _swiss(league, n)
    generate_swiss_round(stage)
    open_match, *others = _regular(stage, 1)
    for match in others:
        report_match(match, 2, 1)
    no_show = stage.entries.get(team=open_match.home_team)
    _withdraw(no_show)
    return stage, open_match, no_show


# --- ST-036: the organizers decide; the next round is not held up ------------------------------


def test_withdrawing_changes_none_of_the_teams_matches(host_client, league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    match = _regular(stage, 1)[0]
    entry = stage.entries.get(team=match.home_team)
    before = (match.status, match.home_team_id, match.away_team_id, match.scheduled_start)

    host_client.post(_url(stage, "tournament:entry_withdraw", eid=entry.pk))

    entry.refresh_from_db()
    match.refresh_from_db()
    assert entry.status == StageEntry.Status.WITHDRAWN
    assert (match.status, match.home_team_id, match.away_team_id, match.scheduled_start) == before


def test_the_withdraw_page_lists_open_matches_with_links_to_reschedule(host_client, league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    match = _regular(stage, 1)[0]
    entry = stage.entries.get(team=match.home_team)

    page = host_client.get(_url(stage, "tournament:entry_withdraw", eid=entry.pk)).content.decode()

    slug = stage.league.tournament.slug
    assert "has 1 open match:" in page
    assert reverse("soccer:match_edit", kwargs={"slug": slug, "number": match.number}) in page
    assert reverse("tournament:calendar", kwargs={"slug": slug}) in page


def test_a_withdrawn_teams_open_match_does_not_block_the_next_round(league):
    stage, open_match, no_show = _no_show_in_round_1(league)

    status = previous_round_status(stage, 2)
    assert (status.state, status.outstanding, status.withdrawn_open) == ("ok", 0, 1)
    row = _row(build_next_round_plan(stage), "Previous round complete")
    assert row.status == "ok"
    assert "1 match of withdrawn teams in round 1 is still open" in row.detail

    generate_swiss_round(stage)

    assert no_show.team_id not in _teams_in(stage, 2)
    open_match.refresh_from_db()
    assert open_match.status == Match.Status.SCHEDULED  # still the organizers' decision


def test_an_active_teams_open_match_still_blocks_the_next_round(league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    _open, played = _regular(stage, 1)
    report_match(played, 2, 1)

    status = previous_round_status(stage, 2)

    assert (status.state, status.outstanding) == ("incomplete", 1)
    assert _row(build_next_round_plan(stage), "Previous round complete").status == "fail"
    with pytest.raises(FixtureGenerationError, match="unplayed"):
        generate_swiss_round(stage)


def test_the_urgent_to_do_stays_after_the_next_round_until_the_match_is_decided(league):
    stage, open_match, no_show = _no_show_in_round_1(league)
    generate_swiss_round(stage)

    def withdrawn_items():
        ctx = TodoContext.load(
            league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
        )
        return [i for i in league_todo(league, ctx=ctx) if i.step == "withdrawn_matches"]

    [item] = withdrawn_items()
    assert item.title.startswith(f"{no_show.team.name} withdrew: 1 open match")

    report_match(open_match, 0, 3)  # decided: forfeited
    assert not withdrawn_items()
