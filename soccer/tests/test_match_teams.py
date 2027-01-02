"""Changing a paired match's teams on its match page: what is refused, what waits for "Change
anyway", what a change does to referees and feeders, and when the teams hear of it."""

import datetime as dt

import pytest
from django.urls import reverse

from core.models import OutboundEmail, TeamEvent
from core.notifications.planner import plan_tournament
from core.teams.schedule import team_schedule
from core.tests.factories import StageEntryFactory, StageFactory, StageRoundFactory, TeamFactory
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.single_elim import WINNER_PREFIX
from soccer.models import Match, MatchReferee
from soccer.publish import matches as publishing
from soccer.publish.snapshot import published_view
from soccer.services.match_teams import TeamChangeError, TeamChangeNeedsConfirmation, change_teams
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory, report_match
from soccer.tests.publish_changes_helpers import _fresh_cache as _fresh_cache
from soccer.tests.publish_changes_helpers import at, publish
from soccer.tests.publish_changes_helpers import world as world
from tests.facets import cases, facet

pytestmark = pytest.mark.django_db

START = dt.datetime(2030, 3, 14, 10, tzinfo=dt.UTC)
TWENTY = dt.timedelta(minutes=20)


def _entered(stage, count, **kw):
    return [StageEntryFactory(stage=stage, **kw).team for _ in range(count)]


def _change(match, home, away, confirmed=True):
    match.refresh_from_db()
    return change_teams(match, home, away, version=match.version, confirmed=confirmed)


def _teams(match):
    match.refresh_from_db()
    return match.home_team, match.away_team


# --- refusals ----------------------------------------------------------------------------


def _played(stage):
    a, b, c = _entered(stage, 3)
    match = report_match(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    return match, (a, c), "Reopen it first."


def _bye(stage):
    a, c = _entered(stage, 2)
    return MatchFactory(stage=stage, home_team=a, away_team=None, is_bye=True), (a, c), "a bye"


def _outside_the_group(stage):
    a, b = _entered(stage, 2, group=1)
    (c,) = _entered(stage, 1, group=2)
    match = MatchFactory(stage=stage, group=1, home_team=a, away_team=b)
    return match, (a, c), "not an active team of group 1"


def _the_same_team_twice(stage):
    a, b = _entered(stage, 2)
    return MatchFactory(stage=stage, home_team=a, away_team=b), (a, a), "cannot play itself"


def _planned_ahead(stage):
    a, b = _entered(stage, 2)
    match, _ = (
        MatchFactory(
            stage=stage,
            home_team=None,
            away_team=None,
            home_placeholder=f"Seed {seed}",
            away_placeholder=f"Seed {seed + 2}",
        )
        for seed in (1, 2)
    )
    return match, (a, b), "planned ahead: Generate sets its teams"


def _unpaired_round(stage, count=3):
    """A Swiss stage with ``count`` teams and two matches of a round not paired yet."""
    swiss = StageFactory(league=stage.league, stage_type="swiss")
    round_ = StageRoundFactory(stage=swiss, index=2, paired_at=None)
    waiting = {
        "home_team": None,
        "away_team": None,
        "home_placeholder": "Round 2 pairing",
        "away_placeholder": "Round 2 pairing",
    }
    one, two = (MatchFactory(stage=swiss, stage_round=round_, **waiting) for _ in range(2))
    return _entered(swiss, count), one, two


def _twice_in_a_round_not_paired_yet(stage):
    (a, _b, c), one, two = _unpaired_round(stage)
    _change(one, a, None)
    return two, (a, c), "is already in"


def _emptying_a_seat_nothing_fills_again(stage):
    a, b = _entered(stage, 2)
    return MatchFactory(stage=stage, home_team=a, away_team=b), (None, b), "Pick a home team"


def facet_a_refused_change_writes_nothing(stage, case):
    match, (home, away), reason = case(stage)
    before = Match.objects.values().get(pk=match.pk)
    with pytest.raises(TeamChangeError, match=reason):
        _change(match, home, away, confirmed=True)
    assert Match.objects.values().get(pk=match.pk) == before


def facet_a_change_from_a_stale_page_is_refused(stage):
    a, b, c = _entered(stage, 3)
    match = MatchFactory(stage=stage, home_team=a, away_team=b)
    with pytest.raises(TeamChangeError, match="changed meanwhile"):
        change_teams(match, a, c, version=match.version - 1)
    assert _teams(match) == (a, b)


def facet_a_match_of_a_round_not_paired_yet_takes_teams_by_hand_and_gives_them_back(stage):
    (a, b, _c), one, _two = _unpaired_round(stage)
    _change(one, a, None)  # one seat, the other left open
    assert _teams(one) == (a, None) and one.away_label == "Round 2 pairing"
    _change(one, a, b)
    assert _teams(one) == (a, b)
    _change(one, None, b)  # a seat can be emptied again
    assert _teams(one) == (None, b) and one.home_label == "Round 2 pairing"


# --- "Change anyway" ---------------------------------------------------------------------


def _busy(stage):
    a, b, c, d = _entered(stage, 4)
    MatchFactory(stage=stage, home_team=c, away_team=d, scheduled_start=START, duration=TWENTY)
    match = MatchFactory(
        stage=stage, home_team=a, away_team=b, scheduled_start=START, duration=TWENTY
    )
    return match, (a, c), "is already busy at this time"


def _interview(stage):
    a, b, c = _entered(stage, 3)
    interview = TeamEvent.objects.create(
        tournament=stage.league.tournament,
        name="Interview",
        kind="interview",
        starts_at=START + dt.timedelta(minutes=10),
        ends_at=START + dt.timedelta(minutes=40),
    )
    interview.teams.set([c])
    match = MatchFactory(
        stage=stage, home_team=a, away_team=b, scheduled_start=START, duration=TWENTY
    )
    return match, (a, c), "is already busy at this time (Interview)"


def _swiss_rematch(stage):
    swiss = StageFactory(league=stage.league, stage_type="swiss")
    a, b, c = _entered(swiss, 3)
    one, two = StageRoundFactory(stage=swiss, index=1), StageRoundFactory(stage=swiss, index=2)
    report_match(MatchFactory(stage=swiss, stage_round=one, home_team=a, away_team=b), 1, 0)
    match = MatchFactory(stage=swiss, stage_round=two, home_team=a, away_team=c)
    return match, (a, b), "Rematch:"


def _feeder_side(stage):
    knockout = StageFactory(league=stage.league, stage_type="single_elim")
    a, b, c, d = _entered(knockout, 4)
    semi = MatchFactory(stage=knockout, home_team=a, away_team=b)
    final = MatchFactory(
        stage=knockout,
        home_team=None,
        home_placeholder=f"{WINNER_PREFIX}{semi.code}",
        away_team=c,
    )
    return final, (d, c), "stops following"


def facet_a_warning_changes_nothing_until_change_anyway(stage, case):
    match, (home, away), warning = case(stage)
    before = _teams(match)
    with pytest.raises(TeamChangeNeedsConfirmation) as asked:
        _change(match, home, away, confirmed=False)
    assert any(warning in line for line in asked.value.warnings)
    assert _teams(match) == before
    _change(match, home, away)
    assert _teams(match) == (home, away)


def facet_after_change_anyway_reporting_the_feeder_leaves_the_side_alone(stage):
    final, (home, away), _ = _feeder_side(stage)
    semi_code = final.home_placeholder.removeprefix(WINNER_PREFIX)
    _change(final, home, away, confirmed=True)
    semi = report_match(Match.objects.get(stage=final.stage, code=semi_code), 2, 1)
    resolve_downstream_placeholders(semi)
    assert _teams(final) == (home, away)
    assert final.home_placeholder == ""


def facet_a_referee_with_a_conflict_against_the_new_team_is_unassigned(stage):
    a, b = _entered(stage, 2)
    newcomer = TeamFactory(league=stage.league, organizations=["Ada School"])
    StageEntryFactory(stage=stage, team=newcomer)
    match = MatchFactory(
        stage=stage, home_team=a, away_team=b, scheduled_start=START, duration=TWENTY
    )
    referee = RefereeFactory(tournament=stage.league.tournament, organizations=["Ada School"])
    MatchRefereeFactory(match=match, referee=referee)
    removed = _change(match, a, newcomer)
    assert [row.referee for row in removed] == [referee]
    assert not MatchReferee.objects.filter(match=match).exists()


# --- the match page ----------------------------------------------------------------------


def _post(client, match, **data):
    slug = match.stage.league.tournament.slug
    url = reverse("soccer:match_teams", kwargs={"slug": slug, "number": match.number})
    return client.post(url, data)


def _nothing_in_particular(stage):
    a, b, c = _entered(stage, 3)
    return MatchFactory(stage=stage, home_team=a, away_team=b), (a, c), ""


def facet_the_match_page_asks_before_a_change_and_changes_after_change_anyway(
    host_client, stage, case
):
    match, (home, away), warning = case(stage)
    before = _teams(match)
    data = {"home_team": home.pk, "away_team": away.pk, "version": match.version}
    page = _post(host_client, match, **data).content.decode()
    assert warning in page and "Change anyway" in page
    assert _teams(match) == before
    assert _post(host_client, match, **data, confirm="1").status_code == 302
    assert _teams(match) == (home, away)


def facet_a_post_without_teams_goes_back_to_the_match_page(host_client, stage):
    a, b = _entered(stage, 2)
    match = MatchFactory(stage=stage, home_team=a, away_team=b)
    assert _post(host_client, match).status_code == 302
    assert _teams(match) == (a, b)


# --- publishing --------------------------------------------------------------------------


def _listed(team):
    return bool(team_schedule(team, public=True)["upcoming"])


def facet_teams_see_and_hear_of_a_change_only_on_publish(world, before, after, line):
    for team in (world.mine, world.rival, world.third):
        StageEntryFactory(stage=world.stage, team=team)
    old_home, old_away = (getattr(world, name) for name in before)
    match = world.match(1, home_team=old_home, away_team=old_away)
    publish(world, match)
    plan_tournament(world.t, at(8))
    had_it = _listed(world.mine)

    _change(match, *(getattr(world, name) for name in after))
    plan_tournament(world.t, at(9))
    assert _listed(world.mine) is had_it
    assert not OutboundEmail.objects.filter(kind="change").exists()

    publishing.publish_changes(world.t)
    assert _listed(world.mine) is not had_it
    plan_tournament(world.t, at(9, 5))
    plan_tournament(world.t, at(9, 30))
    notice = OutboundEmail.objects.get(kind="change")
    assert notice.payload["lines"][0].startswith(line)


def facet_a_result_before_publish_waits_for_publish_with_the_teams(world):
    for team in (world.mine, world.rival, world.third):
        StageEntryFactory(stage=world.stage, team=team)
    match = world.match(1, home_team=world.rival, away_team=world.third)
    publish(world, match)
    _change(match, world.mine, world.third)

    def public_side():
        (view,) = published_view([Match.objects.get(pk=match.pk)])
        return view.public_home_label, view.home_goals

    report_match(Match.objects.get(pk=match.pk), 3, 1)
    assert public_side() == (world.rival.name, None)
    assert (_listed(world.rival), _listed(world.mine)) == (True, False)  # still to play
    publish(world, match)
    assert public_side() == (world.mine.name, 3)


def facet_a_published_placeholder_filled_by_its_feeder_keeps_the_result(world):
    match = world.match(
        1,
        home_team=None,
        away_team=None,
        home_placeholder=f"{WINNER_PREFIX}SO#1:08",
        away_placeholder=f"{WINNER_PREFIX}SO#1:09",
    )
    publish(world, match)
    match.refresh_from_db()
    match.home_team, match.away_team = world.mine, world.rival  # as the feeders' results do
    match.save()
    report_match(match, 3, 1)
    (view,) = published_view([Match.objects.get(pk=match.pk)])
    assert (view.status, view.home_goals) == (Match.Status.COMPLETED, 3)


@pytest.mark.django_db
def test_scenarios(request, stage):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    for p0 in cases(
        "case",
        [
            _played,
            _bye,
            _outside_the_group,
            _the_same_team_twice,
            _planned_ahead,
            _twice_in_a_round_not_paired_yet,
            _emptying_a_seat_nothing_fills_again,
        ],
    ):
        with facet(request, stage) as get:  # a_refused_change_writes_nothing
            facet_a_refused_change_writes_nothing(stage=stage, **p0)
    with facet(
        request, stage
    ) as get:  # a_match_of_a_round_not_paired_yet_takes_teams_by_hand_and_gives_them_back
        facet_a_match_of_a_round_not_paired_yet_takes_teams_by_hand_and_gives_them_back(stage=stage)
    with facet(request, stage) as get:  # a_change_from_a_stale_page_is_refused
        facet_a_change_from_a_stale_page_is_refused(stage=stage)
    for p0 in cases("case", [_busy, _interview, _swiss_rematch, _feeder_side]):
        with facet(request, stage) as get:  # a_warning_changes_nothing_until_change_anyway
            facet_a_warning_changes_nothing_until_change_anyway(stage=stage, **p0)
    with facet(
        request, stage
    ) as get:  # after_change_anyway_reporting_the_feeder_leaves_the_side_alone
        facet_after_change_anyway_reporting_the_feeder_leaves_the_side_alone(stage=stage)
    with facet(
        request, stage
    ) as get:  # a_referee_with_a_conflict_against_the_new_team_is_unassigned
        facet_a_referee_with_a_conflict_against_the_new_team_is_unassigned(stage=stage)
    for p0 in cases("case", [_busy, _nothing_in_particular]):
        with facet(
            request, stage
        ) as get:  # the_match_page_asks_before_a_change_and_changes_after_change_anyway
            facet_the_match_page_asks_before_a_change_and_changes_after_change_anyway(
                host_client=get("host_client"), stage=stage, **p0
            )
    with facet(request, stage) as get:  # a_post_without_teams_goes_back_to_the_match_page
        facet_a_post_without_teams_goes_back_to_the_match_page(
            host_client=get("host_client"), stage=stage
        )
    for p0 in cases(
        ("before", "after", "line"),
        [
            (("rival", "third"), ("mine", "third"), "New: "),
            (("mine", "rival"), ("third", "rival"), "No longer on your schedule: "),
        ],
    ):
        with facet(request, stage) as get:  # teams_see_and_hear_of_a_change_only_on_publish
            facet_teams_see_and_hear_of_a_change_only_on_publish(world=get("world"), **p0)
    with facet(request, stage) as get:  # a_result_before_publish_waits_for_publish_with_the_teams
        facet_a_result_before_publish_waits_for_publish_with_the_teams(world=get("world"))
    with facet(
        request, stage
    ) as get:  # a_published_placeholder_filled_by_its_feeder_keeps_the_result
        facet_a_published_placeholder_filled_by_its_feeder_keeps_the_result(world=get("world"))
