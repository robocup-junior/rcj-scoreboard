"""Pairs set by hand in a Swiss round not paired yet: the draw around them, and the question
"Generate round N" asks before it draws."""

import re
from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import StageRound
from core.teams.schedule import team_schedule
from soccer.fixtures import generate_swiss_round, plan_fixtures
from soccer.fixtures.edits import HAND_SET_KEEP, HAND_SET_REDRAW, FixtureEdits
from soccer.fixtures.proposal import OUTDATED_PREVIEW
from soccer.fixtures.single_elim import plan_single_elim
from soccer.fixtures.swiss import _played_pairs, draw_round
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.publish.matches import REPUBLISH, publish_quietly, set_visibility
from soccer.services.match_teams import change_teams
from soccer.services.swiss_auto_pair import auto_pair_next_round
from soccer.tests.factories import make_soccer_stage, report_match
from soccer.tests.swiss_fixtures_helpers import _play
from soccer.views.fixtures import build_plan
from tests.facets import facet

# --- the draw (no database) ---------------------------------------------------------------


def _ranked(count):
    return [SimpleNamespace(pk=pk) for pk in range(1, count + 1)]


def _pairs(pairing):
    return [(a.pk, b.pk) for a, b in pairing]


def _played(*pairs):
    return {frozenset(pair) for pair in pairs}


@pytest.mark.parametrize(
    ("teams", "kept", "half", "played", "had_bye", "bye", "pairs"),
    [
        # Even remainder: the kept pair is left out, the rest pairs by rank.
        (6, {1, 2}, set(), _played(), set(), None, [(3, 4), (5, 6)]),
        # A kept pair that played before is the organizers' choice; the rest never repeats.
        (6, {1, 2}, set(), _played((1, 2), (3, 4)), set(), None, [(3, 5), (4, 6)]),
        # Odd remainder: the lowest team of the rest without a bye takes it.
        (7, {6, 7}, set(), _played(), {5}, 4, [(1, 2), (3, 5)]),
        # A team set alone into a match is drawn an opponent and never takes the bye.
        (5, set(), {5}, _played(), set(), 4, [(1, 2), (3, 5)]),
        # Two teams set alone sit in different matches, so they are not drawn together.
        (4, set(), {1, 2}, _played(), set(), None, [(1, 3), (2, 4)]),
    ],
)
def test_the_draw_around_pairs_set_by_hand(teams, kept, half, played, had_bye, bye, pairs):
    draw = draw_round(_ranked(teams), played, had_bye, kept=kept, half=half)

    assert (draw.bye.pk if draw.bye else None) == bye
    assert _pairs(draw.pairing) == pairs


def test_the_draw_says_when_nobody_is_left_for_the_bye():
    # Three teams to pair, the only one free to take the bye already had it.
    draw = draw_round(_ranked(3), _played(), {3}, half={1, 2})

    assert draw.needs_bye and draw.bye is None and draw.pairing is None


# --- Generate round 2 ---------------------------------------------------------------------


def _round_two(league, **config):
    """Six teams, round 1 played (1 beat 2, 3 beat 4, 5 beat 6), round 2 planned: its rows."""
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SWISS, entries=6, league=league, swiss_rounds=3, **config
    )
    _play(generate_swiss_round(stage))
    rows = list(Match.objects.filter(stage=stage, stage_round__index=2).order_by("sequence"))
    return stage, [None, *(entry.team for entry in entries)], rows


def _set(match, home, away):
    match = Match.objects.select_related("stage_round").get(pk=match.pk)
    change_teams(match, home, away, version=match.version, confirmed=True)


def _teams(match):
    match.refresh_from_db()
    return match.home_team, match.away_team


def _round_pairs(stage, index=2):
    return {
        frozenset((m.home_team_id, m.away_team_id))
        for m in Match.objects.filter(stage=stage, stage_round__index=index)
    }


def _planned_pairs(stage):
    plan = plan_fixtures(stage)
    return {
        frozenset((plan.team_at(m.home_seat).pk, plan.team_at(m.away_seat).pk))
        for m in plan.matches
    }


def _is_paired(stage, index=2):
    return StageRound.objects.get(stage=stage, index=index).paired_at is not None


def _keeping_draws_only_the_rest(league):
    stage, t, rows = _round_two(league)
    _set(rows[0], t[1], t[2])  # played each other in round 1: the organizers want it again
    _set(rows[1], t[6], None)  # one seat set, the other left open
    earlier = _played_pairs(stage)

    generate_swiss_round(stage, edits=FixtureEdits(hand_set=HAND_SET_KEEP))

    assert _teams(rows[0]) == (t[1], t[2])
    home, away = _teams(rows[1])
    assert home == t[6] and away in (t[3], t[4])
    assert {team for row in rows for team in _teams(row)} == set(t[1:])  # no fourth match
    assert not (_round_pairs(stage) - {frozenset((t[1].pk, t[2].pk))}) & earlier
    assert _is_paired(stage)


def _drawing_again_pairs_as_if_nothing_was_set(league):
    stage, t, rows = _round_two(league)
    usual = _planned_pairs(stage)
    assert frozenset((t[1].pk, t[3].pk)) in usual
    # Set by hand, this pair of round 2 has not played: the draw may still make it.
    _set(rows[2], t[3], t[1])
    _set(rows[0], t[6], None)

    generate_swiss_round(stage, edits=FixtureEdits(hand_set=HAND_SET_REDRAW))

    assert _round_pairs(stage) == usual


def _a_pair_set_by_hand_and_played_is_not_drawn_again(league):
    stage, t, rows = _round_two(league)
    _set(rows[0], t[1], t[6])
    report_match(Match.objects.get(pk=rows[0].pk), 2, 0)

    generate_swiss_round(stage)

    drawn = Match.objects.filter(stage=stage, stage_round__index=2).exclude(pk=rows[0].pk)
    assert {pk for m in drawn for pk in (m.home_team_id, m.away_team_id)} == {
        team.pk for team in (t[2], t[3], t[4], t[5])
    }


def _the_automatic_pairing_keeps_them(league, host):
    stage, t, rows = _round_two(league, auto_pair_next_round=True)
    _set(rows[0], t[1], t[6])
    last = Match.objects.filter(stage=stage, stage_round__index=1).order_by("sequence").last()

    assert auto_pair_next_round(last, actor=host) is not None
    assert _teams(rows[0]) == (t[1], t[6])


def _a_team_set_by_hand_sees_its_match_instead_of_the_round_to_be_decided(league):
    stage, t, rows = _round_two(league)
    _set(rows[0], t[1], None)
    publish_quietly(Match.objects.filter(stage=stage))

    def round_to_be_decided(team):
        schedule = team_schedule(team, public=True)
        listed = schedule["upcoming"] + schedule["unscheduled"]
        return sum("round 2:" in appointment.title for appointment in listed)

    assert (round_to_be_decided(t[1]), round_to_be_decided(t[2])) == (0, 1)

    # Its match cancelled, the team waits for the round's pairing again.
    cancelled = Match.objects.get(pk=rows[0].pk)
    cancelled.status = Match.Status.CANCELLED
    cancelled.save()
    set_visibility(stage.league.tournament, [rows[0].pk], REPUBLISH)
    assert round_to_be_decided(t[1]) == 1


def _urls(stage):
    kwargs = {
        "slug": stage.league.tournament.slug,
        "abbrev": stage.league.abbrev,
        "pk": stage.pk,
    }
    return (
        reverse("tournament:stage_next_round_confirm", kwargs=kwargs),
        reverse("tournament:stage_next_round", kwargs=kwargs),
    )


def _fingerprint(page):
    found = re.search(r'name="fingerprint" value="([^"]+)"', page)
    return found.group(1) if found else None


def _the_page_asks_and_generate_waits_for_the_answer(league, host_client):
    stage, t, rows = _round_two(league)
    _set(rows[0], t[1], t[6])
    page_url, post_url = _urls(stage)

    page = host_client.get(page_url).content.decode()
    assert 'id="hand-set-question"' in page and _fingerprint(page) is None
    assert page.count('name="hand-set"') == 2  # exactly two answers

    # A POST that does not answer writes nothing and asks.
    answer = host_client.post(post_url, {"fingerprint": "x"})
    assert 'id="hand-set-question"' in answer.content.decode()
    assert not _is_paired(stage) and _teams(rows[0]) == (t[1], t[6])


def _the_answer_decides_what_generate_writes(league, host_client, answer):
    stage, t, rows = _round_two(league)
    usual = _planned_pairs(stage)
    _set(rows[0], t[1], t[6])
    page_url, post_url = _urls(stage)

    page = host_client.get(page_url, {"hand-set": answer}).content.decode()
    assert 'id="hand-set-question"' not in page
    # The pairings shown mark the kept pair: both of its teams, and only when it is kept.
    assert len(re.findall(r"data-by-hand>", page)) == (2 if answer == HAND_SET_KEEP else 0)

    done = host_client.post(post_url, {"fingerprint": _fingerprint(page), "hand-set": answer})
    assert done.status_code == 302 and _is_paired(stage)
    if answer == HAND_SET_KEEP:
        assert _teams(rows[0]) == (t[1], t[6])
    else:
        assert _round_pairs(stage) == usual


def _teams_set_after_the_preview_make_it_stale(league, host_client):
    stage, t, rows = _round_two(league)
    _set(rows[0], t[1], t[6])
    page_url, post_url = _urls(stage)
    page = host_client.get(page_url, {"hand-set": HAND_SET_REDRAW}).content.decode()
    fingerprint = _fingerprint(page)
    assert fingerprint
    _set(rows[1], t[2], t[5])  # another organizer, after the answer was given

    answer = host_client.post(post_url, {"fingerprint": fingerprint, "hand-set": HAND_SET_REDRAW})

    assert OUTDATED_PREVIEW in answer.content.decode()
    assert not _is_paired(stage) and _teams(rows[1]) == (t[2], t[5])


def _a_team_in_a_planned_bracket_stops_generate_until_its_seat_is_emptied(league):
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, entries=4, league=league, se_bracket_size=4, third_place_match=False
    )
    semi = plan_single_elim(stage)[0]
    assert build_plan(stage).can_run
    # The Teams card refuses a bracket planned ahead; a team can still get there (site admin).
    semi.home_team = entries[2].team
    semi.save()

    plan = build_plan(stage)
    (failed,) = [p for p in plan.preconditions if p.status == "fail"]
    assert not plan.can_run and semi.code in failed.detail and entries[2].team.name in failed.detail
    assert failed.fix_url.endswith(f"/{semi.number}/edit/")

    _set(semi, None, None)
    assert _teams(semi) == (None, None) and build_plan(stage).can_run


@pytest.mark.django_db
def test_pairs_set_by_hand_in_a_round_not_paired_yet(league, host, host_client):
    """Facets of one league; each builds its own Swiss stage (0.1 s) and is rolled back."""
    for check in (
        _keeping_draws_only_the_rest,
        _drawing_again_pairs_as_if_nothing_was_set,
        _a_pair_set_by_hand_and_played_is_not_drawn_again,
        _a_team_set_by_hand_sees_its_match_instead_of_the_round_to_be_decided,
        _a_team_in_a_planned_bracket_stops_generate_until_its_seat_is_emptied,
    ):
        with facet(check.__name__, host_client):
            check(league)
    with facet("_the_automatic_pairing_keeps_them", host_client):
        _the_automatic_pairing_keeps_them(league, host)
    with facet("_the_page_asks_and_generate_waits_for_the_answer", host_client):
        _the_page_asks_and_generate_waits_for_the_answer(league, host_client)
    with facet("_teams_set_after_the_preview_make_it_stale", host_client):
        _teams_set_after_the_preview_make_it_stale(league, host_client)
    for answer in (HAND_SET_KEEP, HAND_SET_REDRAW):
        with facet(f"_the_answer_decides_what_generate_writes[{answer}]", host_client):
            _the_answer_decides_what_generate_writes(league, host_client, answer)
