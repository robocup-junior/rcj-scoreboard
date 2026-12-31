import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import League
from core.roles import Cap
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from soccer.fixtures import generate_single_elim
from soccer.models import Match
from soccer.results.tournament_export import tables as export_tables
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from soccer.tests.standings_views_helpers import completed, entered_teams, leaf_url
from soccer.views.standings import pdf_tables
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def stage_url(stage):
    league = stage.league
    return reverse(
        "soccer:stage_standings",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


@pytest.fixture
def linked(client_for):
    """The stage page is closed to the public: a referee is linked here with no league caps."""
    return client_for("referee")


def body(client, stage):
    response = client.get(stage_url(stage))
    assert response.status_code == 200
    return response.content.decode()


def facet_unknown_slug_signs_in_foreign_stage_404s_and_a_rescue_stage_is_refused(
    client, client_for, public_tournament, stage
):
    missing = reverse(
        "soccer:stage_standings", kwargs={"slug": "does-not-exist", "abbrev": "XXX", "pk": 1}
    )
    response = client.get(missing)
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={missing}"
    other = LeagueFactory(tournament=public_tournament)
    foreign = reverse(
        "soccer:stage_standings",
        kwargs={"slug": public_tournament.slug, "abbrev": other.abbrev, "pk": stage.pk},
    )
    assert client_for("host").get(foreign).status_code == 404
    # A rescue stage is refused under its own league.
    league = LeagueFactory(tournament=public_tournament, league_type=League.Type.RESCUE)
    rescue = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    assert client_for("anon").get(stage_url(rescue)).status_code == 302
    assert client_for("host").get(stage_url(rescue)).status_code == 404


def facet_the_full_page_says_nothing_is_published_then_shows_every_stage_table_and_each_stage_its_own(
    client, linked, public_tournament, league, stage
):
    assert b"Nothing published yet" in client.get(leaf_url(league)).content
    done = StageFactory(league=league, order=100, name="Groups")
    live = StageFactory(league=league, order=101, name="Knockout")
    completed(done, *entered_teams(done, "Alfa", "Bravo"), 1, 0)
    completed(live, *entered_teams(live, "Cee", "Dee"), 1, 0)
    MatchFactory(stage=live)
    html = client.get(leaf_url(league)).content.decode()
    assert html.index("Alfa") < html.index("Cee")
    # A stage page shows only its own table.
    html = body(linked, done)
    assert "Alfa" in html and "Cee" not in html
    assert f'href="{stage_url(live)}"' not in html


def facet_ranked_rows_show_the_cap_note_the_tie_break_and_the_cut_line(
    linked, public_tournament, league, stage
):
    alpha, bravo, charlie = entered_teams(stage, "Alpha", "Bravo", "Charlie")
    completed(stage, alpha, bravo, 2, 0)
    completed(stage, alpha, charlie, 2, 0)
    completed(stage, bravo, charlie, 1, 1)
    html = body(linked, stage)
    assert 0 < html.index("Alpha") < html.index("Bravo")
    assert html.index("Alpha") < html.index("Charlie")
    assert "Updated" in html and "ago" in html
    assert "data-qualifies=" not in html
    assert "data-cut=" not in html
    # Bravo and Charlie are level: the fallback badge says how they are listed.
    assert "listed by start no." in html
    assert "Teams are ordered by points, goal difference, then head-to-head" in html

    # The counted goals note shows once with the cap example.
    delta, echo = entered_teams(stage, "Delta", "Echo")
    completed(stage, delta, echo, 15, 3)
    stage.league.goal_diff_cap = 10
    stage.league.save()
    html = body(linked, stage)
    assert html.count('id="st-cap-note"') == 1
    assert "(for example 15:3 counts as 13:3)" in html
    assert 'style="margin:0' not in html  # the padding lives in the stylesheet

    # The cut line marks the qualifiers of the receiving stage.
    target = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfigFactory(stage=target, se_bracket_size=2)
    target.soccer_config.seed_source_stage = stage
    target.soccer_config.save(update_fields=["seed_source_stage"])
    html = body(linked, stage)
    assert html.count('data-qualifies="true"') == 2
    assert html.count('data-qualifies="false"') == 3
    assert html.count('data-cut="true"') == 1


def facet_buchholz_in_the_order_ranks_level_teams_and_shows_its_column(
    linked, public_tournament, stage
):
    alpha, bravo, charlie, delta = entered_teams(stage, "Alpha", "Bravo", "Charlie", "Delta")
    completed(stage, alpha, charlie, 1, 0)
    completed(stage, bravo, delta, 5, 0)
    completed(stage, charlie, delta, 1, 0)
    # Three teams on 3 points. By goal difference Bravo (+5) leads Alpha (+1) and Charlie (0).
    html = body(linked, stage)
    assert html.index("Bravo") < html.index("Alpha") < html.index("Charlie")
    assert "data-buchholz" not in html

    # Buchholz first: Alpha and Charlie met opponents with 3 points, Bravo one with none.
    stage.league.tiebreak_order = ["buchholz", "goal_difference"]
    stage.league.save()
    html = body(linked, stage)
    assert html.index("Alpha") < html.index("Charlie") < html.index("Bravo") < html.index("Delta")
    assert re.findall(r"<td[^>]*data-buchholz>(\d+)</td>", html) == ["3", "3", "0", "6"]
    assert "Teams are ordered by points, Buchholz (opponents&#x27; points), then goal" in html
    (table,) = pdf_tables(stage.league, stage, frozenset(), overall=False)
    assert table.headers[-2:] == ["BH", "Pts"] and table.rows[0][-2:] == ["3", "3"]
    ((_title, headers, rows),) = dict(export_tables(stage.league))[stage]
    assert headers[-2:] == ["Buchholz", "Points"] and rows[0][-2:] == (3, 3)


def facet_groups_the_final_ranking_label_and_the_abbreviations_on_one_stage(
    linked, public_tournament, stage
):
    SoccerStageConfigFactory(stage=stage)
    group1 = entered_teams(stage, "G1_0", "G1_1", group=1)
    group2 = entered_teams(stage, "G2_0", "G2_1", group=2)
    completed(stage, *group1, 2, 0, group=1)
    completed(stage, *group2, 1, 1, group=2)
    html = body(linked, stage)
    assert html.index("Group 1") < html.index("Group 2") < html.index("Overall")
    for team in group1 + group2:
        assert team.name in html
    for abbr, title in [
        ("P", "Played"),
        ("GF", "Goals for"),
        ("GD", "Goal difference"),
        ("Pts", "Points"),
    ]:
        assert f'<abbr title="{title}">{abbr}</abbr>' in html
    # W-32: with no finals stage the table is the final ranking, once published by hand (D-V4-14).
    assert "Final ranking" not in html
    stage.league.final_ranking_published_at = timezone.now()
    stage.league.save(update_fields=["final_ranking_published_at"])
    assert "Final ranking" in body(linked, stage)


def stage_action_url(name, stage, namespace="tournament"):
    league = stage.league
    return reverse(
        f"{namespace}:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def facet_the_empty_standings_explain_themselves_for_each_state_of_the_stage(
    linked, client_for, schedule_viewer_for, public_tournament, stage
):
    # No fixtures yet: a visitor gets neutral text, the host is pointed at teams and fixtures.
    html = body(linked, stage)
    assert "No fixtures yet" in html and "No standings to show" not in html
    assert "Updated" not in html
    assert stage_action_url("entry_list", stage) not in html
    assert stage_action_url("stage_progress", stage, "soccer") not in html
    assert stage_action_url("entry_list", stage) in body(client_for("host"), stage)
    # A schedule viewer cannot edit entries, so the link stays with league.configure.
    viewer = schedule_viewer_for(stage.league.tournament)
    assert stage_action_url("entry_list", stage) not in body(viewer, stage)

    # Teams without fixtures show no ranked table.
    alpha, bravo = entered_teams(stage, "Alpha", "Bravo")
    html = body(linked, stage)
    assert "No fixtures yet" in html and "Alpha" not in html
    assert 'class="table standings"' not in html

    # Unreported fixtures link progress for scorers; the zero-row table lists the entered teams.
    match = MatchFactory(stage=stage, home_team=alpha, away_team=bravo)
    progress = stage_action_url("stage_progress", stage, "soccer")
    visitor = body(linked, stage)
    assert "No results recorded yet" in visitor and progress not in visitor
    assert "Alpha" in visitor and "Bravo" in visitor
    assert progress in body(client_for("scorer"), stage)
    # A single elimination does not promise a table, nor does an all-cancelled stage.
    stage.stage_type = "single_elim"
    stage.save()
    html = body(linked, stage)
    assert "No results recorded yet" in html and "Standings fill in" not in html
    stage.stage_type = "round_robin"
    stage.save()
    match.status = Match.Status.CANCELLED
    match.save()
    html = body(linked, stage)
    assert "No results recorded yet" in html and "Standings fill in" not in html

    # No explanation once a result is in.
    completed(stage, alpha, bravo, 1, 0)
    html = body(linked, stage)
    assert "No results recorded yet" not in html and "No fixtures yet" not in html


def _played_final(public_tournament, *, finish=True):
    """A generated two-team knockout; the first team wins the final when ``finish``."""
    stage = StageFactory(
        league=LeagueFactory(tournament=public_tournament), stage_type="single_elim", name="Finals"
    )
    SoccerStageConfigFactory(stage=stage, se_bracket_size=2)
    for seed, name in enumerate(("Alpha", "Beta"), start=1):
        StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league, name=name), seed=seed)
    (final,) = generate_single_elim(stage)
    if finish:
        report_match(final, 3, 1)
    return stage


def facet_knockout_without_results_keeps_the_empty_state(linked, public_tournament):
    html = body(linked, _played_final(public_tournament, finish=False))
    assert "No results recorded yet" in html
    assert "Final ranking" not in html and "Ranking so far" not in html


def _public_pages(client, league):
    """The full standings page and the league page's standings panel, as ``client`` sees them."""
    full = client.get(leaf_url(league)).content.decode()
    page = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    panel = client.get(page).content.decode().split('id="league-standings"')[1]
    return full, panel


def facet_a_knockout_ranking_is_internal_until_published_and_final_only_when_last(
    client, linked, client_for, public_tournament
):
    stage = _played_final(public_tournament)
    league = stage.league
    host = client_for("host")
    # S08b: until the final ranking is published, the public sees no knockout places.
    hidden = "The ranking shows here once it is published."
    for html in (body(linked, stage), *_public_pages(client, league)):
        assert "Won the final" not in html and "Ranking so far" not in html
        assert hidden in html
    for html in (body(host, stage), *_public_pages(host, league)):
        assert "Won the final" in html and "Final ranking internal" in html
        assert "once it is published" not in html
    html = body(host, stage)
    assert "knockout rankings stay hidden" in html
    assert "The public sees the live standings only" not in html

    # Before the last stage is done there is no publish button; the ranking itself says internal.
    extra = StageFactory(league=league, name="Extra stage", order=stage.order + 1)
    for html in (body(host, stage), _public_pages(host, league)[1]):
        assert "Ranking so far" in html and "data-ranking-internal" in html
        assert "Final ranking internal" not in html
    (table,) = pdf_tables(league, stage, frozenset({Cap.SCHEDULE_EDIT}), overall=False)
    assert table.title.endswith(" · Internal")

    # Published, a knockout followed by another stage is not the final ranking.
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    for html in (body(host, stage), _public_pages(host, league)[1]):
        assert "Ranking so far" in html and "data-ranking-internal" not in html
    (table,) = pdf_tables(league, stage, frozenset({Cap.SCHEDULE_EDIT}), overall=False)
    assert "Internal" not in table.title
    html = body(linked, stage)
    assert "Ranking so far" in html and "Final ranking" not in html
    full, panel = _public_pages(client, league)
    assert "Final ranking" not in full and "Final ranking" not in panel

    # The finished knockout shows its final ranking, to teams and the public alike.
    extra.delete()
    html = body(linked, stage)
    assert "Final ranking" in html and "Ranking so far" not in html
    assert "No standings to show" not in html
    assert html.index("Alpha") < html.index("Beta")
    assert "Won the final" in html and "Lost the final" in html
    for html in _public_pages(client, league):
        assert "Won the final" in html and "Final ranking" in html
        assert "once it is published" not in html


def test_the_stage_standings_part_1(
    client, client_for, public_tournament, stage, linked, league, schedule_viewer_for
):
    """The stage standings pages: one stage per facet, each rolled back (run_facets). (Part 1 of 2.)"""
    run_facets(
        locals(),
        facet_a_knockout_ranking_is_internal_until_published_and_final_only_when_last,
    )


def test_the_stage_standings_part_2(
    client, client_for, public_tournament, stage, linked, league, schedule_viewer_for
):
    """The stage standings pages: one stage per facet, each rolled back (run_facets). (Part 2 of 2.)"""
    run_facets(
        locals(),
        facet_unknown_slug_signs_in_foreign_stage_404s_and_a_rescue_stage_is_refused,
        facet_the_full_page_says_nothing_is_published_then_shows_every_stage_table_and_each_stage_its_own,
        facet_ranked_rows_show_the_cap_note_the_tie_break_and_the_cut_line,
        facet_buchholz_in_the_order_ranks_level_teams_and_shows_its_column,
        facet_groups_the_final_ranking_label_and_the_abbreviations_on_one_stage,
        facet_the_empty_standings_explain_themselves_for_each_state_of_the_stage,
        facet_knockout_without_results_keeps_the_empty_state,
    )
