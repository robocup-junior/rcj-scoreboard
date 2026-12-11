"""A team withdrawn from a running Swiss stage (#314).

Organizers decide what happens to its open matches; they no longer hold up the next round
(ST-036). While the latest round has no results it can be paired again with the teams still
playing, without unlocking the team list (ST-039).
"""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import StageEntry, StageRound
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from soccer.fixtures import (
    FixtureGenerationError,
    generate_swiss_round,
    previous_round_status,
    review_fixtures,
)
from soccer.fixtures.edits import warnings_for
from soccer.fixtures.fill_checks import fill_problems
from soccer.models import STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
    report_match,
)
from soccer.views.swiss import build_next_round_plan

pytestmark = pytest.mark.django_db

REGENERATE = "tournament:stage_regenerate_round"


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


def _bye_team_id(stage, index):
    return Match.objects.get(stage=stage, stage_round__index=index, is_bye=True).home_team_id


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
    # Round 1 has no results yet: re-pairing it without the team is offered too.
    assert f"{_url(stage, REGENERATE)}?bench={entry.team_id}" in page


def test_the_withdraw_page_offers_no_regenerate_once_the_round_has_a_result(host_client, league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    match, other = _regular(stage, 1)
    report_match(other, 2, 1)
    entry = stage.entries.get(team=match.home_team)

    page = host_client.get(_url(stage, "tournament:entry_withdraw", eid=entry.pk)).content.decode()

    assert "has 1 open match:" in page
    assert _url(stage, REGENERATE) not in page


def test_the_withdraw_pop_up_opens_the_page_while_the_round_can_be_regenerated(host_client, league):
    """The text-only pop-up cannot link the regenerate option, so the page has to open."""
    stage = _swiss(league)
    generate_swiss_round(stage)
    match, other = _regular(stage, 1)
    entry = stage.entries.get(team=match.home_team)
    url = _url(stage, "tournament:entry_withdraw", eid=entry.pk)
    fetch = {"X-Requested-With": "fetch"}

    assert "action" not in host_client.get(url, headers=fetch).json()
    report_match(other, 2, 1)
    assert host_client.get(url, headers=fetch).json()["action"] == (
        f"Yes, withdraw {entry.team.name}"
    )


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


# --- ST-039: regenerate the latest round while it has no results ------------------------------


def test_regenerating_round_1_refills_its_rows_without_unlocking_the_team_list(league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    first, second = _regular(stage, 1)
    later = Match.objects.filter(stage=stage, stage_round__index__gt=1).count()
    no_show = stage.entries.get(team=second.away_team)
    _withdraw(no_show)

    round_ = generate_swiss_round(stage, regenerate=True)

    assert round_.index == 1
    [kept] = _regular(stage, 1)
    assert kept.pk == first.pk  # the first slot keeps its row; the other is deleted
    assert not Match.objects.filter(pk=second.pk).exists()
    assert Match.objects.filter(stage=stage, stage_round__index=1, is_bye=True).count() == 1
    assert no_show.team_id not in _teams_in(stage, 1)
    assert len(_teams_in(stage, 1)) == 3
    assert not stage.entries.filter(frozen_at__isnull=True).exists()  # no Unfreeze
    assert Match.objects.filter(stage=stage, stage_round__index__gt=1).count() == later


def test_regenerating_ignores_the_rounds_own_pairings_and_bye():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=3, swiss_rounds=3)
    generate_swiss_round(stage)
    for match in _regular(stage, 1):
        report_match(match, 2, 1)
    generate_swiss_round(stage)
    bye_before = _bye_team_id(stage, 2)
    [pair_before] = [{m.home_team_id, m.away_team_id} for m in _regular(stage, 2)]

    review = review_fixtures(stage, regenerate=True)
    assert warnings_for(stage, review) == []  # neither a rematch nor a second bye

    generate_swiss_round(stage, regenerate=True)

    # Had the round's own bye counted as a prior one, the bye would have moved.
    assert _bye_team_id(stage, 2) == bye_before
    assert [{m.home_team_id, m.away_team_id} for m in _regular(stage, 2)] == [pair_before]


def _six_with_seed_2_withdrawn(league):
    """Round 1 (1v2, 4v3, 5v6) paired at one time; regenerating without seed 2 pairs 1v3 in
    the first row and 5v4 in the second, deletes the third and gives 6 the bye."""
    stage = _swiss(league, n=6)
    generate_swiss_round(stage)
    start = datetime.datetime(2027, 7, 1, 9, 0, tzinfo=datetime.UTC)
    for match in _regular(stage, 1):
        match.scheduled_start, match.duration = start, datetime.timedelta(minutes=20)
        match.save(update_fields=["scheduled_start", "duration"])
    by_seed = {e.seed: e.team for e in stage.entries.all()}
    _withdraw(stage.entries.get(seed=2))
    return stage, by_seed, start


def test_regenerating_keeps_a_referee_whose_team_stays_in_the_row(league):
    stage, by_seed, _start = _six_with_seed_2_withdrawn(league)
    first, second, _third = _regular(stage, 1)
    stays = MatchRefereeFactory(match=first)  # seed 1 stays in the first row
    RefereeTeamConflictFactory(referee=stays.referee, team=by_seed[1])
    goes = MatchRefereeFactory(match=second)  # seed 5 is newly placed in the second row
    RefereeTeamConflictFactory(referee=goes.referee, team=by_seed[5])

    generate_swiss_round(stage, regenerate=True)

    first.refresh_from_db()
    second.refresh_from_db()
    assert {first.home_team, first.away_team} == {by_seed[1], by_seed[3]}
    assert {second.home_team, second.away_team} == {by_seed[5], by_seed[4]}
    assert MatchReferee.objects.filter(pk=stays.pk).exists()
    assert not MatchReferee.objects.filter(pk=goes.pk).exists()


def test_regenerating_does_not_clash_with_the_rows_it_deletes(league):
    stage, by_seed, start = _six_with_seed_2_withdrawn(league)
    # Seed 5 moves from the third row (deleted) to the second, at the same time: no clash.
    review = review_fixtures(stage, regenerate=True)
    assert [p for p in fill_problems(stage, review.proposal) if p.kind == "team_overlap"] == []
    # A real clash with a match that stays is still reported.
    MatchFactory(
        stage=make_soccer_stage(league=league)[0],
        home_team=by_seed[3],
        scheduled_start=start,
        duration=datetime.timedelta(minutes=20),
    )
    review = review_fixtures(stage, regenerate=True)
    [first, *_rest] = _regular(stage, 1)
    clashes = [p for p in fill_problems(stage, review.proposal) if p.kind == "team_overlap"]
    assert [p.code for p in clashes] == [first.code]


def test_a_round_with_a_result_cannot_be_regenerated(host_client, league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    report_match(_regular(stage, 1)[0], 2, 1)

    plan = build_next_round_plan(stage, regenerate=True)
    assert _row(plan, "Round 1 has no results").status == "fail"
    with pytest.raises(FixtureGenerationError, match="cannot be regenerated"):
        generate_swiss_round(stage, regenerate=True)
    resp = host_client.post(_url(stage, REGENERATE), {"fingerprint": "x"})
    assert resp.status_code == 200
    assert b"Submission blocked" in resp.content


def test_the_regenerate_page_withdraws_the_benched_team_and_repairs_the_round(host_client, league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    no_show = stage.entries.get(team=_regular(stage, 1)[1].away_team)
    url = _url(stage, REGENERATE)

    preview = host_client.get(url, {"bench": no_show.team_id})
    assert preview.status_code == 200
    plan = preview.context["plan"]
    assert plan.can_run
    resp = host_client.post(url, {"fingerprint": plan.fingerprint, "bench": no_show.team_id})

    assert resp.status_code == 302
    [flash] = [str(m) for m in get_messages(resp.wsgi_request)]
    assert "Regenerated round 1 with 1 match and 1 bye." in flash
    no_show.refresh_from_db()
    assert no_show.status == StageEntry.Status.WITHDRAWN
    assert no_show.team_id not in _teams_in(stage, 1)
    assert StageRound.objects.get(stage=stage, index=1).paired_at is not None


def test_the_fixtures_page_offers_regenerate_while_the_round_has_no_results(host_client, league):
    stage = _swiss(league)
    generate_swiss_round(stage)
    url = _url(stage, "tournament:entry_list")

    assert "Regenerate round 1" in host_client.get(url).content.decode()
    report_match(_regular(stage, 1)[0], 2, 1)
    assert "Regenerate round 1" not in host_client.get(url).content.decode()
