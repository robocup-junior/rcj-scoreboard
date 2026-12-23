"""The league page for visitors and people below the committee: a schedule panel and the
results the committee has published."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, StageFactory
from rescue.models import RescuePublishedRound
from rescue.tests.factories import RescueRoundFactory
from soccer.tests.factories import MatchFactory, report_match

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _page(client, league):
    """The page's public panels: Schedule, then Results when something is published."""
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    html = client.get(url).content.decode()
    return html.split('<div class="panel" id="stages-panel">')[0]


def _standings(stage):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse("soccer:stage_standings", kwargs=kwargs)


def _full(league):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return reverse("soccer:league_standings", kwargs=kwargs)


def _league(tournament, abbrev, league_type="soccer"):
    return LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=league_type)


def _publish_final_ranking(league):
    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])


def test_the_league_page_for_visitors_and_people_below_the_committee(client_for, public_tournament):
    anon = client_for("anon")

    # No standings panel until something is published; the schedule panel is the league's
    # calendar.
    quiet = _league(public_tournament, "S1")
    MatchFactory(stage=StageFactory(league=quiet))
    html = _page(anon, quiet)
    assert 'id="league-standings"' not in html
    data_url = reverse("tournament:public_calendar", kwargs={"slug": public_tournament.slug})
    assert f'"data": "{data_url}?league=S1"' in html

    # The standings panel heads the full standings link, for a visitor and a referee; a stage
    # with only an internal result stays out.
    league = _league(public_tournament, "S2")
    played = StageFactory(league=league, name="Groups", order=1)
    hidden = StageFactory(league=league, name="Knockout", order=2)
    report_match(MatchFactory(stage=played), 2, 1)
    report_match(MatchFactory(stage=hidden, visibility="internal"), 1, 0)
    for role in ("anon", "referee"):
        html = _page(client_for(role), league)
        head = html.split('id="league-standings"')[1].split("<table")[0]
        assert f'href="{_full(league)}"' in head and "Full standings" in head, role
        assert _standings(played) not in html and "Groups standings" not in html, role
        assert _standings(hidden) not in html and "Final ranking" not in html, role

    # A published final ranking heads the panel.
    league = _league(public_tournament, "S3")
    groups = StageFactory(league=league, name="Groups", order=1)
    final = StageFactory(league=league, name="Final stage", order=2)
    report_match(MatchFactory(stage=groups), 2, 1)
    report_match(MatchFactory(stage=final), 1, 0)
    _publish_final_ranking(league)
    panel = _page(anon, league).split('id="league-standings"')[1]
    assert "Final ranking" in panel and "Final stage" in panel

    # A stage added after it is published is not called final.
    league = _league(public_tournament, "S4")
    final = StageFactory(league=league, name="Final stage", order=1)
    report_match(MatchFactory(stage=final), 1, 0)
    _publish_final_ranking(league)
    extra = StageFactory(league=league, name="Extra stage", order=2)
    MatchFactory(stage=extra)
    panel = _page(anon, league).split('id="league-standings"')[1]
    assert "Final ranking" not in panel and "Extra stage" not in panel
    assert "Final stage" in panel
    # Half played, the added stage is the current standings, not the final ranking.
    report_match(MatchFactory(stage=extra), 2, 0)
    panel = _page(anon, league).split('id="league-standings"')[1]
    assert "Final ranking" not in panel and "Extra stage" in panel

    # A visitor sees the current stage's standings and no Teams, Fields & rooms squares.
    league = _league(public_tournament, "S5")
    done = StageFactory(league=league, name="Groups", order=1)
    current = StageFactory(league=league, name="Second round", order=2)
    report_match(MatchFactory(stage=done), 2, 1)
    report_match(MatchFactory(stage=current), 3, 0)
    MatchFactory(stage=current)
    html = anon.get(_url(league)).content.decode()
    panel = html.split('id="league-standings"')[1].split('<div class="panel" id="stages-panel">')[0]
    assert "Second round" in panel and "Full standings" in panel
    assert 'class="card-link"' not in html

    # The full standings show every stage with a result, internal ones too, and no filter.
    league = _league(public_tournament, "S6")
    groups = StageFactory(league=league, name="Groups", order=1)
    playoffs = StageFactory(league=league, name="Playoffs", order=2)
    knockout = StageFactory(league=league, name="Knockout", order=3)
    StageFactory(league=league, name="Finals", order=4)
    report_match(MatchFactory(stage=groups), 1, 0)
    report_match(MatchFactory(stage=playoffs), 2, 0)
    report_match(MatchFactory(stage=knockout, visibility="internal"), 3, 0)
    response = anon.get(_full(league))
    assert response.status_code == 200
    html = response.content.decode()
    assert html.index(">Groups<") < html.index(">Playoffs<") < html.index(">Knockout<")
    assert ">Finals<" not in html
    assert 'class="fbar' not in html and 'role="tab"' not in html

    # A rescue league's page does not link the soccer schedule; a committee keeps the workspace
    # on its own sport's leagues only.
    rescue = _league(public_tournament, "RL", "rescue")
    html = _page(anon, rescue)
    assert 'id="league-schedule"' in html
    assert reverse("soccer:schedule", kwargs={"slug": public_tournament.slug}) not in html
    assert 'id="league-schedule"' not in _page(client_for("soccer.committee"), quiet)
    rescue_committee = client_for("rescue.committee")
    assert 'id="league-schedule"' not in _page(rescue_committee, rescue)
    assert 'id="league-schedule"' in _page(rescue_committee, quiet)


def test_the_sport_overview_and_the_dashboard_below_the_committee(client_for, public_tournament):
    league = _league(public_tournament, "SO")
    played = StageFactory(league=league, name="Round robin", order=1)
    StageFactory(league=league, name="Knockout", order=2)
    report_match(MatchFactory(stage=played), 2, 1)
    rescue = _league(public_tournament, "RL", "rescue")
    day = StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Day 1")
    RescuePublishedRound.objects.create(stage=day, round=RescueRoundFactory(stage=day))
    slug = public_tournament.slug
    landing = reverse("soccer:landing", kwargs={"slug": slug})

    # The overview hides the referees below the committee.
    for role, button in (("anon", "View"), ("soccer.committee", "Manage")):
        html = client_for(role).get(landing).content.decode()
        assert ("Roster, league eligibility" in html) == (role != "anon"), role
        assert f">{button}</a>" in html, role
    # Its stage pills link the league's full standings.
    soccer = client_for("anon").get(landing).content.decode()
    assert f'<a class="pill" href="{_full(league)}">Round robin</a>' in soccer
    assert '<span class="pill">Knockout</span>' in soccer
    rescue_html = client_for("anon").get(reverse("rescue:landing", kwargs={"slug": slug}))
    assert f'<a class="pill" href="{_full(rescue)}">Day 1</a>' in rescue_html.content.decode()

    # Below the committee the dashboard has no leagues, teams, referees line.
    html = (
        client_for("soccer.inspector")
        .get(reverse("tournament:dashboard", kwargs={"slug": slug}))
        .content.decode()
    )
    tasks = html.split("data-my-tasks")[1].split("</ul>")[0]
    assert reverse("tournament:referee_list", kwargs={"slug": slug}) not in tasks


def _url(league):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return reverse("tournament:league_detail", kwargs=kwargs)
