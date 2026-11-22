"""The league page for visitors and people below the committee: a schedule panel and the
results the committee has published."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, StageFactory
from rescue.models import RescueRankingConfig
from soccer import publishing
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


def _full(league):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return reverse("soccer:league_standings", kwargs=kwargs)


@pytest.mark.parametrize("role", ["anon", "referee"])
def test_standings_panel_heads_the_full_standings_link(client_for, public_tournament, role):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    played = StageFactory(league=league, name="Groups", order=1)
    hidden = StageFactory(league=league, name="Knockout", order=2)
    report_match(MatchFactory(stage=played), 2, 1)
    report_match(MatchFactory(stage=hidden, visibility="internal"), 1, 0)

    html = _page(client_for(role), league)
    head = html.split('id="league-standings"')[1].split("<table")[0]
    assert f'href="{_full(league)}"' in head and "Full standings" in head
    assert _standings(played) not in html and "Groups standings" not in html
    assert _standings(hidden) not in html and "Final ranking" not in html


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


def test_stage_added_after_the_published_final_ranking_is_not_called_final(
    client, public_tournament
):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    final = StageFactory(league=league, name="Final stage", order=1)
    report_match(MatchFactory(stage=final), 1, 0)
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    extra = StageFactory(league=league, name="Extra stage", order=2)
    MatchFactory(stage=extra)

    panel = _page(client, league).split('id="league-standings"')[1]
    assert "Final ranking" not in panel and "Extra stage" not in panel
    assert "Final stage" in panel
    # Half played, the added stage is the current standings, not the final ranking.
    report_match(MatchFactory(stage=extra), 2, 0)
    panel = _page(client, league).split('id="league-standings"')[1]
    assert "Final ranking" not in panel and "Extra stage" in panel


def test_no_standings_panel_until_something_is_published(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    MatchFactory(stage=StageFactory(league=league))
    assert 'id="league-standings"' not in _page(client, league)


def test_rescue_league_page_does_not_link_the_soccer_schedule(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    html = _page(client, league)
    assert 'id="league-schedule"' in html
    assert reverse("soccer:schedule", kwargs={"slug": public_tournament.slug}) not in html


def test_schedule_placeholder_gives_way_to_up_next(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    placeholder = "The schedule for this league will appear here."
    assert placeholder in _page(client, league)
    stage = StageFactory(league=league)
    match = MatchFactory(stage=stage)
    publishing.set_visibility(public_tournament, [match.pk], publishing.PUBLISH)
    assert placeholder not in _page(client, league)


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
    kwargs = {"slug": public_tournament.slug, "abbrev": "SO"}
    for name in ("tournament:team_list", "tournament:field_list"):
        assert reverse(name, kwargs=kwargs) not in html


def _full_standings(client, league):
    response = client.get(_full(league))
    assert response.status_code == 200
    return response.content.decode()


def test_full_standings_shows_every_stage_with_a_result_and_no_filter(client, public_tournament):
    """Standings are never gated by visibility: an internal result shows its stage too."""
    league = LeagueFactory(tournament=public_tournament, abbrev="SIR", league_type="soccer")
    groups = StageFactory(league=league, name="Groups", order=1)
    playoffs = StageFactory(league=league, name="Playoffs", order=2)
    knockout = StageFactory(league=league, name="Knockout", order=3)
    StageFactory(league=league, name="Finals", order=4)
    report_match(MatchFactory(stage=groups), 1, 0)
    report_match(MatchFactory(stage=playoffs), 2, 0)
    report_match(MatchFactory(stage=knockout, visibility="internal"), 3, 0)

    html = _full_standings(client, league)
    assert html.index(">Groups<") < html.index(">Playoffs<") < html.index(">Knockout<")
    assert ">Finals<" not in html
    assert 'class="fbar' not in html and 'role="tab"' not in html


def test_full_standings_of_a_rescue_league_are_its_disclosed_rankings(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    for name, disclose in (("Day 1", True), ("Day 2", True), ("Day 3", False)):
        stage = StageFactory(league=league, league_app="rescue", stage_type="line", name=name)
        RescueRankingConfig.objects.create(stage=stage, disclose=disclose)

    html = _full_standings(client, league)
    assert "Day 1" in html and "Day 2" in html and "Day 3" not in html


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


def test_overview_stage_pills_link_the_league_full_standings(client, public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    played = StageFactory(league=league, name="Round robin", order=1)
    StageFactory(league=league, name="Knockout", order=2)
    report_match(MatchFactory(stage=played), 2, 1)
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    day = StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Day 1")
    RescueRankingConfig.objects.create(stage=day, disclose=True)
    slug = public_tournament.slug

    soccer = client.get(reverse("soccer:landing", kwargs={"slug": slug})).content.decode()
    assert f'<a class="pill" href="{_full(league)}">Round robin</a>' in soccer
    assert '<span class="pill">Knockout</span>' in soccer
    rescue_html = client.get(reverse("rescue:landing", kwargs={"slug": slug})).content.decode()
    assert f'<a class="pill" href="{_full(rescue)}">Day 1</a>' in rescue_html


def test_committee_sees_workspace_only_on_its_own_sports_leagues(client_for, public_tournament):
    soccer = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RE", league_type="rescue")
    client = client_for("rescue.committee")

    def workspace(league):
        return "league-schedule" not in client.get(_url(league)).content.decode()

    assert workspace(rescue) and not workspace(soccer)


def _url(league):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return reverse("tournament:league_detail", kwargs=kwargs)
