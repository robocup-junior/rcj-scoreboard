"""The soccer award ranking: rows from the league's Overall graph, ties, ranks and hand overrides."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer.results import award_ranking as ar
from soccer.results.stage_ranking import gameplay_places
from tests.facets import run_facets

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


def facet_gameplay_places_come_from_the_last_complete_stage_derived_from_results(league):
    """Completion is derived from the matches, never from ``Stage.status``."""
    from core.tests.factories import StageEntryFactory, StageFactory
    from soccer.tests.factories import MatchFactory, report_match

    assert gameplay_places(league) == {}
    StageFactory(league=league)  # no matches: not complete
    assert gameplay_places(league) == {}

    stage = StageFactory(league=league, order=5)
    teams = TeamFactory.create_batch(2, league=league)
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    played = MatchFactory(stage=stage, home_team=teams[0], away_team=teams[1])
    assert gameplay_places(league) == {}  # a scheduled match is still to play
    # The stored status is ignored in both directions.
    assert stage.status == "draft"
    report_match(played, 2, 0)
    assert gameplay_places(league) == {teams[0].pk: 1, teams[1].pk: 2}

    # A later stage with an unplayed match is not finished: the places stay with stage 5.
    later = StageFactory(league=league, order=9)
    MatchFactory(stage=later)
    assert gameplay_places(league) == {teams[0].pk: 1, teams[1].pk: 2}


def facet_query_count_is_fixed_per_league(league):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def count():
        with CaptureQueriesContext(connection) as ctx:
            ar.award_ranking(league)
        return len(ctx)

    ar.award_ranking(league)  # warm the content-type cache
    TeamFactory.create_batch(2, league=league)
    few = count()
    TeamFactory.create_batch(20, league=league)
    assert count() == few


def facet_organizer_override_needs_a_reason_shows_and_resets(client, league):
    from auditlog.models import LogEntry

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    team = TeamFactory(league=league)
    kw = {"slug": league.tournament.slug, "abbrev": "SOC"}
    url = reverse("soccer:award_ranking_override", kwargs=kw)
    client.post(url, {"team": team.pk, "total": "42", "reason": "", "action": "set"})
    league.tournament.refresh_from_db()
    assert "overrides" not in league.tournament.award_scoring  # a reason is required
    client.post(url, {"team": team.pk, "total": "42", "reason": "Jury recount", "action": "set"})
    page = client.get(reverse("soccer:ranking_overall", kwargs={"slug": kw["slug"]}))
    token = page.context["cards"][0]["rows"][0]["override_token"]
    page = page.content.decode()
    assert "overridden" in page and "Jury recount" in page and "42" in page
    assert ar.award_ranking(league).rows[0].computed_total is not None
    assert any(
        "Jury recount" in (entry.additional_data or {}).get("override", "")
        for entry in LogEntry.objects.all()
    )
    client.post(url, {"team": team.pk, "action": "reset", "token": token})
    stale = client.post(url, {"team": team.pk, "token": token, "total": "42", "reason": "Old copy"})
    assert stale.status_code == 409 and stale.context["settings"]["Reason"] == "Old copy"
    league.tournament.refresh_from_db()
    assert league.tournament.award_scoring["overrides"] == {}


def facet_a_final_without_the_tick_after_semis_gives_places_one_to_four(league):
    """1, 2 from the final; 3, 4 from the semi-finals ranking (the losers in seed order), which is
    worked out once for both."""
    from unittest.mock import patch

    from core.tests.factories import StageFactory
    from soccer.fixtures import generate_single_elim
    from soccer.models import STAGE_TYPE_SINGLE_ELIM
    from soccer.results import stage_ranking
    from soccer.services.auto_seed import auto_seed_from_source
    from soccer.tests.factories import SoccerStageConfigFactory, make_soccer_stage, report_match

    semis, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=4,
        league=league,
        se_bracket_size=4,
        knockout_format="single_round",
        third_place_match=False,
    )
    seeds = {e.team_id: e.seed for e in entries}
    generate_single_elim(semis)
    for match in semis.matches.all():
        report_match(match, 1, 0)  # the home side (the better seed) wins
    final = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=semis.order + 1)
    SoccerStageConfigFactory(
        stage=final,
        se_bracket_size=2,
        third_place_match=False,
        seed_source_stage=semis,
        takes_from_place=1,
        takes_to_place=2,
    )
    auto_seed_from_source(final)
    generate_single_elim(final)
    report_match(final.matches.get(), 1, 0)
    with patch.object(stage_ranking, "final_ranking", wraps=stage_ranking.final_ranking) as ranked:
        places = gameplay_places(league)
    assert [call.args[0].pk for call in ranked.call_args_list] == [final.pk, semis.pk]
    assert sorted((p, seeds[t]) for t, p in places.items()) == [(1, 1), (2, 2), (3, 3), (4, 4)]


@pytest.fixture
def host(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    return user


def facet_an_undefined_score_gives_no_total_and_no_rank_but_a_hand_set_total_still_counts(
    league, host_client
):
    from documents.tests.scoring_helpers import give_empty_graph

    give_empty_graph(league)
    first = TeamFactory(league=league, name="First")
    TeamFactory(league=league, name="Second")

    ranking = ar.award_ranking(league)

    assert ranking.defined is False
    assert [(r.team.name, r.total, r.rank) for r in ranking.rows] == [
        ("First", None, None),
        ("Second", None, None),
    ]
    # The parts the graph does not have are dashes too, not 0.
    assert [(r.gameplay, r.document_points) for r in ranking.rows] == [(None, None)] * 2
    html = host_client.get(
        reverse("soccer:ranking_overall", kwargs={"slug": league.tournament.slug})
    ).content.decode()
    assert "has no parts yet, so no score is worked out" in html
    tournament = league.tournament
    tournament.award_scoring = {"overrides": {str(first.pk): {"total": 7.0, "reason": "by hand"}}}
    tournament.save()
    rows = ar.award_ranking(league).rows
    assert [(r.team.name, r.total, r.rank) for r in rows] == [
        ("First", 7, 1),
        ("Second", None, None),
    ]


def facet_a_stored_graph_that_cannot_be_read_gives_an_undefined_ranking_not_an_error(league):
    from documents.models import RankingSettings

    team = TeamFactory(league=league, name="Only")
    stored = RankingSettings.objects.get(league=league).scoring_graph
    stored.definition = {"version": 1, "nodes": "not a list", "links": []}
    stored.save()

    ranking = ar.award_ranking(league)

    assert ranking.defined is False and "cannot be read" in ranking.error
    assert [(r.team, r.total, r.rank) for r in ranking.rows] == [(team, None, None)]


def test_the_award_ranking(league, client, host, host_client):
    """The award ranking: one league per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_gameplay_places_come_from_the_last_complete_stage_derived_from_results,
        facet_query_count_is_fixed_per_league,
        facet_organizer_override_needs_a_reason_shows_and_resets,
        facet_a_final_without_the_tick_after_semis_gives_places_one_to_four,
        facet_an_undefined_score_gives_no_total_and_no_rank_but_a_hand_set_total_still_counts,
        facet_a_stored_graph_that_cannot_be_read_gives_an_undefined_ranking_not_an_error,
    )
