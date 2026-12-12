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
from soccer.models import Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.tests.standings_views_helpers import completed, entered_teams, leaf_url

pytestmark = pytest.mark.django_db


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


def test_unknown_slug_signs_in_and_foreign_stage_404s(client, client_for, public_tournament, stage):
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


@pytest.mark.parametrize(("who", "status"), [("anon", 302), ("host", 404)])
def test_rescue_stage_is_refused_under_its_own_league(client_for, public_tournament, who, status):
    league = LeagueFactory(tournament=public_tournament, league_type=League.Type.RESCUE)
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )

    assert client_for(who).get(stage_url(stage)).status_code == status


def test_full_page_shows_every_stage_table(client, public_tournament, league):
    done = StageFactory(league=league, order=0, name="Groups")
    live = StageFactory(league=league, order=1, name="Knockout")
    completed(done, *entered_teams(done, "Alfa", "Bravo"), 1, 0)
    completed(live, *entered_teams(live, "Cee", "Dee"), 1, 0)
    MatchFactory(stage=live)
    html = client.get(leaf_url(league)).content.decode()
    assert html.index("Alfa") < html.index("Cee")


def test_full_page_says_when_nothing_is_published(client, public_tournament, stage):
    response = client.get(leaf_url(stage.league))
    assert response.status_code == 200
    assert b"Nothing published yet" in response.content


def test_ranked_rows_with_last_updated_header(linked, public_tournament, stage):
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


def test_counted_goals_note_shows_once_with_the_cap_example(linked, public_tournament, stage):
    alpha, bravo = entered_teams(stage, "Alpha", "Bravo")
    completed(stage, alpha, bravo, 15, 3)
    stage.league.goal_diff_cap = 10
    stage.league.save()
    html = body(linked, stage)
    assert html.count('id="st-cap-note"') == 1
    assert "(for example 15:3 counts as 13:3)" in html
    assert 'style="margin:0' not in html  # the padding lives in the stylesheet


def test_stage_without_matches_explains_no_fixtures(linked, public_tournament, stage):
    html = body(linked, stage)
    assert "No fixtures yet" in html
    assert "No standings to show" not in html
    assert "Updated" not in html


def test_cut_line_marks_qualifiers(linked, public_tournament, league, stage):
    target = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfigFactory(stage=target, se_bracket_size=2)
    target.soccer_config.seed_source_stage = stage
    target.soccer_config.save(update_fields=["seed_source_stage"])
    teams = entered_teams(stage, "Alpha", "Bravo", "Charlie", "Delta")
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            completed(stage, home, away, 4 - i, 0)
    html = body(linked, stage)
    assert html.count('data-qualifies="true"') == 2
    assert html.count('data-qualifies="false"') == 2
    assert html.count('data-cut="true"') == 1


def test_fallback_tie_break_badge(linked, public_tournament, stage):
    completed(stage, *entered_teams(stage, "Alpha", "Bravo"), 1, 1)
    assert "listed by start no." in body(linked, stage)
    assert "Teams are ordered by points, goal difference, then head-to-head" in body(linked, stage)


def test_the_last_stage_table_is_labelled_final_ranking_once_complete(
    linked, public_tournament, stage
):
    """W-32: with no finals stage the table is the final ranking, and the page says so."""
    completed(stage, *entered_teams(stage, "Alpha", "Bravo"), 2, 0)
    # Published by hand (D-V4-14): the public reads live standings until then.
    assert "Final ranking" not in body(linked, stage)
    stage.league.final_ranking_published_at = timezone.now()
    stage.league.save(update_fields=["final_ranking_published_at"])
    assert "Final ranking" in body(linked, stage)


def test_multi_group_stage_renders_each_group_and_overall(linked, public_tournament, stage):
    group1 = entered_teams(stage, "G1_0", "G1_1", group=1)
    group2 = entered_teams(stage, "G2_0", "G2_1", group=2)
    completed(stage, *group1, 2, 0, group=1)
    completed(stage, *group2, 1, 1, group=2)
    html = body(linked, stage)
    assert html.index("Group 1") < html.index("Group 2") < html.index("Overall")
    for team in group1 + group2:
        assert team.name in html


def test_stage_page_shows_only_its_own_table(linked, public_tournament, league):
    seeding = StageFactory(league=league, order=0, name="Seeding")
    playoffs = StageFactory(league=league, order=1, name="Playoffs")
    completed(seeding, *entered_teams(seeding, "Alpha", "Beta"), 1, 0)
    completed(playoffs, *entered_teams(playoffs, "Gamma", "Delta"), 2, 0)

    html = body(linked, seeding)
    assert "Alpha" in html and "Gamma" not in html
    assert f'href="{stage_url(playoffs)}"' not in html


def stage_action_url(name, stage, namespace="tournament"):
    league = stage.league
    return reverse(
        f"{namespace}:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestEmptyStandingsExplanation:
    def test_visitor_sees_neutral_text_before_fixtures(self, linked, public_tournament, stage):
        html = body(linked, stage)
        assert "No fixtures yet" in html
        assert stage_action_url("entry_list", stage) not in html
        assert stage_action_url("stage_progress", stage, "soccer") not in html

    def test_host_is_pointed_at_teams_and_fixtures(self, client_for, schedule_viewer_for, stage):
        html = body(client_for("host"), stage)
        assert stage_action_url("entry_list", stage) in html
        # A schedule viewer cannot edit entries, so the link stays with league.configure.
        viewer = schedule_viewer_for(stage.league.tournament)
        assert stage_action_url("entry_list", stage) not in body(viewer, stage)

    def test_unreported_fixtures_link_progress_for_scorers(
        self, client_for, public_tournament, stage
    ):
        alpha, bravo = entered_teams(stage, "Alpha", "Bravo")
        MatchFactory(stage=stage, home_team=alpha, away_team=bravo)
        progress = stage_action_url("stage_progress", stage, "soccer")
        visitor = body(client_for("referee"), stage)
        assert "No results recorded yet" in visitor
        assert progress not in visitor
        # The zero-row table still lists the entered teams.
        assert "Alpha" in visitor and "Bravo" in visitor
        assert progress in body(client_for("scorer"), stage)

    def test_no_explanation_once_a_result_is_in(self, linked, public_tournament, stage):
        completed(stage, *entered_teams(stage, "Alpha", "Bravo"), 1, 0)
        html = body(linked, stage)
        assert "No results recorded yet" not in html
        assert "No fixtures yet" not in html

    def test_teams_without_fixtures_show_no_ranked_table(self, linked, public_tournament, stage):
        entered_teams(stage, "Alpha", "Bravo")
        html = body(linked, stage)
        assert "No fixtures yet" in html
        assert "Alpha" not in html
        assert 'class="table standings"' not in html

    def test_single_elim_does_not_promise_a_table(self, linked, public_tournament, stage):
        stage.stage_type = "single_elim"
        stage.save()
        alpha, bravo = entered_teams(stage, "Alpha", "Bravo")
        MatchFactory(stage=stage, home_team=alpha, away_team=bravo)
        html = body(linked, stage)
        assert "No results recorded yet" in html
        assert "Standings fill in" not in html

    def test_all_cancelled_does_not_promise_a_table(self, linked, public_tournament, stage):
        alpha, bravo = entered_teams(stage, "Alpha", "Bravo")
        MatchFactory(stage=stage, home_team=alpha, away_team=bravo, status=Match.Status.CANCELLED)
        html = body(linked, stage)
        assert "No results recorded yet" in html
        assert "Standings fill in" not in html


def test_standings_headers_explain_their_abbreviations(linked, public_tournament):
    stage = StageFactory(league=LeagueFactory(tournament=public_tournament))
    SoccerStageConfigFactory(stage=stage)
    a, b = entered_teams(stage, "Alpha", "Beta")
    completed(stage, a, b, 2, 1)
    body = linked.get(stage_url(stage)).content.decode()
    for abbr, title in [
        ("P", "Played"),
        ("GF", "Goals for"),
        ("GD", "Goal difference"),
        ("Pts", "Points"),
    ]:
        assert f'<abbr title="{title}">{abbr}</abbr>' in body


def _played_final(public_tournament, *, finish=True):
    """A generated two-team knockout; the first team wins the final when ``finish``."""
    from soccer.fixtures import generate_single_elim
    from soccer.tests.factories import report_match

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


def test_finished_knockout_shows_its_final_ranking(linked, public_tournament):
    stage = _played_final(public_tournament)
    stage.league.final_ranking_published_at = timezone.now()
    stage.league.save(update_fields=["final_ranking_published_at"])
    html = body(linked, stage)
    assert "Final ranking" in html and "Ranking so far" not in html
    assert "No standings to show" not in html
    assert html.index("Alpha") < html.index("Beta")
    assert "Won the final" in html and "Lost the final" in html


def test_a_knockout_followed_by_another_stage_is_not_the_final_ranking(
    client, linked, public_tournament
):
    stage = _played_final(public_tournament)
    league = stage.league
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    StageFactory(league=league, name="Extra stage", order=stage.order + 1)

    html = body(linked, stage)
    assert "Ranking so far" in html and "Final ranking" not in html
    full = reverse(
        "soccer:league_standings", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    assert "Final ranking" not in client.get(full).content.decode()
    page = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    panel = client.get(page).content.decode().split('id="league-standings"')[1]
    assert "Ranking so far" in panel and "Final ranking" not in panel


def test_knockout_without_results_keeps_the_empty_state(linked, public_tournament):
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


def test_public_pages_hide_a_knockout_ranking_until_published(client, public_tournament):
    """S08b: until the final ranking is published, the public sees no knockout places."""
    stage = _played_final(public_tournament)
    for html in _public_pages(client, stage.league):
        assert "Won the final" not in html and "Ranking so far" not in html
        assert "The ranking shows here once it is published." in html


def test_teams_and_referees_do_not_see_an_unpublished_knockout_ranking(linked, public_tournament):
    html = body(linked, _played_final(public_tournament))
    assert "Won the final" not in html
    assert "The ranking shows here once it is published." in html


def test_public_pages_show_a_knockout_ranking_once_published(client, public_tournament):
    stage = _played_final(public_tournament)
    stage.league.final_ranking_published_at = timezone.now()
    stage.league.save(update_fields=["final_ranking_published_at"])
    for html in _public_pages(client, stage.league):
        assert "Won the final" in html and "Final ranking" in html
        assert "once it is published" not in html


def test_hosts_see_an_unpublished_knockout_ranking(client_for, public_tournament):
    stage = _played_final(public_tournament)
    host = client_for("host")
    for html in (body(host, stage), *_public_pages(host, stage.league)):
        assert "Won the final" in html and "Final ranking internal" in html
        assert "once it is published" not in html


def test_hosts_see_an_unfinished_knockout_ranking_marked_internal(client_for, public_tournament):
    """Before the last stage is done there is no publish button; the ranking itself says internal."""
    from soccer.views.standings import pdf_tables

    stage = _played_final(public_tournament)
    league = stage.league
    StageFactory(league=league, name="Extra stage", order=stage.order + 1)
    host = client_for("host")
    for html in (body(host, stage), _public_pages(host, league)[1]):
        assert "Ranking so far" in html and "data-ranking-internal" in html
        assert "Final ranking internal" not in html
    (table,) = pdf_tables(league, stage, frozenset({Cap.SCHEDULE_EDIT}), overall=False)
    assert table.title.endswith(" · Internal")

    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    for html in (body(host, stage), _public_pages(host, league)[1]):
        assert "Ranking so far" in html and "data-ranking-internal" not in html
    (table,) = pdf_tables(league, stage, frozenset({Cap.SCHEDULE_EDIT}), overall=False)
    assert "Internal" not in table.title


def test_publish_hint_says_knockout_rankings_stay_hidden(client_for, public_tournament):
    stage = _played_final(public_tournament)
    html = body(client_for("host"), stage)
    assert "knockout rankings stay hidden" in html
    assert "The public sees the live standings only" not in html
