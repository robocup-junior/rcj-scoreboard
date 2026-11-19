"""The league page for visitors and people below the committee: a schedule panel and the
results the committee has published."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, StageFactory
from rescue.models import RescueRankingConfig
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db


def _page(client, league):
    """The page's public panels: Schedule, then Results when something is published."""
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    html = client.get(url).content.decode()
    return html.split('<div class="meta-row">')[0]


def _standings(stage):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse("soccer:stage_standings", kwargs=kwargs)


@pytest.mark.parametrize("role", ["anon", "referee"])
def test_standings_panel_links_only_published_stages(client_for, public_tournament, role):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    played = StageFactory(league=league, name="Groups", order=1)
    hidden = StageFactory(league=league, name="Knockout", order=2)
    report_match(MatchFactory(stage=played), 2, 1)
    report_match(MatchFactory(stage=hidden, visibility="internal"), 1, 0)

    html = _page(client_for(role), league)
    panel = html.split('id="league-standings"')[1]
    assert "Groups standings" in panel and _standings(played) in panel
    assert _standings(hidden) not in html and "Final ranking" not in html
    assert 'id="league-results"' not in html


def test_published_final_ranking_heads_the_standings_panel(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    groups = StageFactory(league=league, name="Groups", order=1)
    final = StageFactory(league=league, name="Final stage", order=2)
    report_match(MatchFactory(stage=groups), 2, 1)
    report_match(MatchFactory(stage=final), 1, 0)
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])

    panel = _page(client, league).split('id="league-standings"')[1]
    assert "Final ranking" in panel and "Final stage" in panel
    assert _standings(groups) in panel and _standings(final) in panel


def test_no_standings_panel_until_something_is_published(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    MatchFactory(stage=StageFactory(league=league))
    assert 'id="league-standings"' not in _page(client, league)


def test_rescue_results_are_the_disclosed_rankings(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    shown = StageFactory(league=league, league_app="rescue", stage_type="line", name="Day 1")
    kept = StageFactory(league=league, league_app="rescue", stage_type="line", name="Day 2")
    RescueRankingConfig.objects.create(stage=shown, disclose=True)
    RescueRankingConfig.objects.create(stage=kept, disclose=False)
    html = _page(client, league)
    kwargs = {"slug": public_tournament.slug, "abbrev": "RL"}
    assert reverse("rescue:stage_ranking", kwargs={**kwargs, "pk": shown.pk}) in html
    assert reverse("rescue:stage_ranking", kwargs={**kwargs, "pk": kept.pk}) not in html


def test_committee_keeps_the_workspace(client_for, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    assert 'id="league-schedule"' not in _page(client_for("soccer.committee"), league)


def test_visitor_sees_the_current_stage_standings_and_no_teams_fields_buttons(
    client, public_tournament
):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    done = StageFactory(league=league, name="Groups", order=1)
    current = StageFactory(league=league, name="Second round", order=2)
    report_match(MatchFactory(stage=done), 2, 1)
    report_match(MatchFactory(stage=current), 3, 0)
    MatchFactory(stage=current)
    url = reverse(
        "tournament:league_detail", kwargs={"slug": public_tournament.slug, "abbrev": "SO"}
    )
    html = client.get(url).content.decode()

    panel = html.split('id="league-standings"')[1].split('<div class="meta-row">')[0]
    assert "Second round" in panel and "Full standings" in panel
    assert _standings(current) in panel
    kwargs = {"slug": public_tournament.slug, "abbrev": "SO"}
    for name in ("tournament:team_list", "tournament:field_list"):
        assert reverse(name, kwargs=kwargs) not in html


def _full_standings(client, tournament, **params):
    url = reverse("soccer:league_standings", kwargs={"slug": tournament.slug, "abbrev": "SIR"})
    response = client.get(url, params)
    assert response.status_code == 200
    return response.content.decode()


def test_full_standings_shows_a_card_per_chosen_league_across_sports(client, public_tournament):
    soccer = LeagueFactory(tournament=public_tournament, abbrev="SIR", league_type="soccer")
    report_match(MatchFactory(stage=StageFactory(league=soccer, name="Pool")), 1, 0)
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    day1 = StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Day 1")
    RescueRankingConfig.objects.create(stage=day1, disclose=True)
    other = LeagueFactory(tournament=public_tournament, abbrev="LW", league_type="soccer")
    report_match(MatchFactory(stage=StageFactory(league=other, name="Other pool")), 1, 0)

    html = _full_standings(client, public_tournament, league=["SIR", "RL"])
    assert 'id="standings-SIR"' in html and "Pool" in html
    assert 'id="standings-RL"' in html and "Day 1" in html
    assert 'id="standings-LW"' not in html and 'value="LW"' in html
    assert "2 of 3 leagues" in html


def test_full_standings_offers_only_what_is_published(client, public_tournament):
    soccer = LeagueFactory(tournament=public_tournament, abbrev="SIR", league_type="soccer")
    report_match(MatchFactory(stage=StageFactory(league=soccer, name="Groups", order=1)), 1, 0)
    knockout = StageFactory(league=soccer, name="Knockout", order=2)
    report_match(MatchFactory(stage=knockout, visibility="internal"), 2, 0)
    internal = LeagueFactory(tournament=public_tournament, abbrev="EM", league_type="soccer")
    report_match(MatchFactory(stage=StageFactory(league=internal), visibility="internal"), 1, 0)
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    hidden = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    RescueRankingConfig.objects.create(stage=hidden, disclose=False)

    html = _full_standings(client, public_tournament)
    assert 'id="standings-SIR"' in html and "Groups" in html and "Knockout" not in html
    for abbrev in ("EM", "RL"):
        assert f'value="{abbrev}"' not in html and f'id="standings-{abbrev}"' not in html


@pytest.mark.parametrize(("role", "button"), [("anon", "View"), ("soccer.committee", "Manage")])
def test_sport_overview_hides_referees_below_committee(client_for, public_tournament, role, button):
    LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    url = reverse("soccer:landing", kwargs={"slug": public_tournament.slug})
    html = client_for(role).get(url).content.decode()
    assert ("Roster, league eligibility" in html) == (role != "anon")
    assert f">{button}</a>" in html


def test_below_committee_dashboard_has_no_leagues_teams_referees_line(
    client_for, public_tournament
):
    html = (
        client_for("soccer.scorekeeper")
        .get(reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug}))
        .content.decode()
    )
    tasks = html.split("data-my-tasks")[1].split("</ul>")[0]
    assert reverse("tournament:referee_list", kwargs={"slug": public_tournament.slug}) not in tasks
