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
def test_soccer_results_show_only_what_is_published(client_for, public_tournament, role):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    played = StageFactory(league=league, name="Groups", order=1)
    hidden = StageFactory(league=league, name="Knockout", order=2)
    report_match(MatchFactory(stage=played), 2, 1)
    report_match(MatchFactory(stage=hidden, visibility="internal"), 1, 0)
    client = client_for(role)

    html = _page(client, league)
    assert "Schedule" in html and "Results" in html
    assert _standings(played) in html
    assert _standings(hidden) not in html
    assert "Final ranking" not in html

    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    assert "Final ranking" in _page(client, league)


def test_no_results_panel_until_something_is_published(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    MatchFactory(stage=StageFactory(league=league))
    assert 'id="league-results"' not in _page(client, league)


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
    for name in ("tournament:team_list", "tournament:field_list", "soccer:league_standings"):
        assert reverse(name, kwargs=kwargs) not in html


def test_full_standings_league_filter_opens_the_other_league(client, public_tournament):
    LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    other = LeagueFactory(tournament=public_tournament, abbrev="LW", league_type="soccer")
    stage = StageFactory(league=other, name="Pool")
    report_match(MatchFactory(stage=stage), 1, 0)
    url = reverse(
        "soccer:league_standings", kwargs={"slug": public_tournament.slug, "abbrev": "SO"}
    )
    response = client.get(url, {"league": "LW"}, follow=True)
    assert response.redirect_chain[-1][0] == _standings(stage)
    assert "Pool" in response.content.decode()


def test_full_standings_league_filter_opens_a_rescue_ranking_and_back(client, public_tournament):
    LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    day1 = StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Day 1")
    hidden = StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Day 2")
    RescueRankingConfig.objects.create(stage=day1, disclose=True)
    RescueRankingConfig.objects.create(stage=hidden, disclose=False)
    kwargs = {"slug": public_tournament.slug}
    url = reverse("soccer:league_standings", kwargs={**kwargs, "abbrev": "SO"})

    response = client.get(url, {"league": "RL"}, follow=True)
    ranking = reverse("rescue:stage_ranking", kwargs={**kwargs, "abbrev": "RL", "pk": day1.pk})
    assert response.redirect_chain[-1][0] == ranking
    html = response.content.decode()
    assert 'value="SO"' in html and "Day 2" not in html

    back = client.get(ranking, {"league": "SO"})
    assert back.url == url


def test_rescue_league_with_nothing_disclosed_says_so(client, public_tournament):
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    StageFactory(league=rescue, league_app="rescue", stage_type="line")
    url = reverse(
        "soccer:league_standings", kwargs={"slug": public_tournament.slug, "abbrev": "RL"}
    )
    response = client.get(url)
    assert response.status_code == 200
    assert "Nothing published yet" in response.content.decode()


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
