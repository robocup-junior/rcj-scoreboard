"""League dashboard / detail / create / edit / delete views.

Each test walks one scenario: it builds the world once and checks its facets in sequence.
"""

import datetime
import html
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from inspection.models import LeagueInspection
from soccer.fixtures import generate_round_robin, generate_single_elim, generate_swiss_round
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

FROZEN = datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)


def _league_url(name, league, abbrev=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": abbrev or league.abbrev}
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _soccer(**fields):
    scoring = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}
    return {"league_type": "soccer", **scoring, **fields}


def _rescue(subleague="line"):
    return {
        "name": "Rescue Line",
        "abbrev": "RL",
        "league_type": "rescue",
        "rescue_subleague": subleague,
    }


def _leagues_url(tournament):
    """Choose leagues: the list hosts reorder, edit, delete and add leagues on."""
    return reverse("tournament:league_select", kwargs={"slug": tournament.slug})


def _create_url(tournament):
    return reverse("tournament:league_create", kwargs={"slug": tournament.slug})


def _row_html(html, league):
    """The list row of ``league`` (up to the next row)."""
    return html.split(f'data-pk="{league.pk}"', 1)[1].split("data-pk=", 1)[0]


# --- the list of leagues ---------------------------------------------------


@pytest.mark.sweep
def test_choose_leagues_lists_leagues_in_order_with_their_controls(
    client_for, public_tournament, league
):
    tournament = public_tournament
    leagues_url = _leagues_url(tournament)
    host = client_for("host")
    # The list's address (and the Leagues crumb) lead to where the caller finds leagues.
    listed = reverse("tournament:league_list", kwargs={"slug": tournament.slug})
    assert host.get(listed).url == leagues_url
    assert client_for("soccer.committee").get(listed).url == reverse(
        "tournament:dashboard", kwargs={"slug": tournament.slug}
    )
    host = client_for("host")
    tournament.is_archived = True
    tournament.save()
    assert "leagues" not in host.get(listed).url  # nothing to manage: the dashboard
    tournament.is_archived = False
    tournament.save()

    TeamFactory(league=league)
    free = LeagueFactory(tournament=tournament, abbrev="SV", name="Vision", order=1000)
    for abbrev, name, order in [("Z", "Zed", 1003), ("A", "Alpha", 1001), ("M", "Mid", 1002)]:
        LeagueFactory(tournament=tournament, abbrev=abbrev, name=name, order=order)

    page = host.get(leagues_url).content.decode()
    panel = page.split('id="your-leagues"', 1)[1].split("</section>", 1)[0]
    for name in ("league_create", "league_reorder"):
        assert reverse(f"tournament:{name}", kwargs={"slug": tournament.slug}) in page, name
    assert _league_url("league_detail", league) in panel
    assert _league_url("league_edit", league) in panel
    assert _league_url("league_delete", free) in panel
    assert panel.index("Alpha") < panel.index("Mid") < panel.index("Zed")

    # Delete is off, with the reason, while a league has teams.
    busy = _row_html(page, league)
    assert re.search(r"<button[^>]*disabled[^>]*>Delete</button>", busy)
    assert "In use: 1 team." in busy
    assert _league_url("league_delete", league) not in page
    assert f'action="{_league_url("league_delete", free)}"' in _row_html(page, free)


# --- host-only pages -------------------------------------------------------


@pytest.mark.sweep
def test_a_committee_edits_a_league_but_cannot_delete_it_or_move_the_grid_start(
    client, public_tournament, league
):
    """The "every soccer league" start is the tournament's setting (Schedule settings needs
    tournament settings), so a league editor without it neither sees nor uses it."""
    template = public_tournament.schedule_template
    template.grid_anchor = datetime.time(9)
    template.save(update_fields=["grid_anchor"])
    committee = UserFactory()
    give_permission(committee, public_tournament, "soccer.committee")
    client.force_login(committee)
    delete = _league_url("league_delete", league)
    edit = _league_url("league_edit", league)
    assert client.get(delete).status_code == 403
    assert client.post(delete, {"confirm": "1"}).status_code == 403
    assert public_tournament.leagues.filter(pk=league.pk).exists()
    detail = client.get(_league_url("league_detail", league)).content.decode()
    assert edit in detail
    assert delete not in detail

    edit_page = client.get(edit)
    assert edit_page.status_code == 200
    assert "apply_grid_anchor_to_leagues" not in edit_page.content.decode()
    data = _soccer(
        name=league.name,
        abbrev=league.abbrev,
        grid_anchor="10:30",
        apply_grid_anchor_to_leagues="on",
    )
    assert client.post(edit, data).status_code == 302
    template.refresh_from_db()
    assert template.grid_anchor == datetime.time(9)


# --- create / edit ---------------------------------------------------------


@pytest.mark.sweep
def test_create_a_league_and_edit_a_rescue_league(host_client, tournament):
    create = _create_url(tournament)
    response = host_client.post(create, _soccer(name="Infrared", abbrev="ir"))
    league = tournament.leagues.get()
    assert (league.name, league.abbrev, league.order) == ("Infrared", "IR", 1)
    assert response["Location"] == _league_url("league_detail", league)
    assert not league.stages.exists(), "a soccer league provisions no stages"

    host_client.post(create, _soccer(name="Third", abbrev="THIRD"))
    LeagueFactory(tournament=tournament, order=5)
    host_client.post(create, _soccer(name="Last", abbrev="LAST"))
    assert tournament.leagues.get(abbrev="THIRD").order == 2
    assert tournament.leagues.get(abbrev="LAST").order == 6

    response = host_client.post(create, _soccer(name="IR 2", abbrev="IR"))
    assert response.status_code == 400, "duplicate abbrev"
    assert tournament.leagues.filter(abbrev="IR").count() == 1

    response = host_client.post(create, _rescue(subleague=""))
    assert response.status_code == 400
    assert "rescue_subleague" in response.context["form"].errors
    assert not tournament.leagues.filter(abbrev="RL").exists()

    assert host_client.post(create, _rescue("simulation")).status_code == 302
    rescue = tournament.leagues.get(abbrev="RL")
    assert rescue.rescue_config.subleague == "simulation"
    assert list(
        rescue.stages.order_by("order").values_list("name", "stage_type", "league_app")
    ) == [("Main competition", "simulation", "rescue")]
    # Editing keeps the subleague and the stage types.
    url = _league_url("league_edit", rescue)
    assert host_client.get(url).status_code == 200
    data = {**_soccer(name="Rescue Line 2", abbrev="RL"), "rescue_subleague": "maze"}
    assert host_client.post(url, data).status_code == 302
    rescue.refresh_from_db()
    assert (rescue.name, rescue.league_type) == ("Rescue Line 2", "rescue")
    assert rescue.points_win is None
    assert rescue.rescue_config.subleague == "simulation"
    assert rescue.stages.get(name="Main competition").stage_type == "simulation"


def test_the_add_league_form_offers_standard_leagues_once(host_client, tournament):
    create = _create_url(tournament)
    text = host_client.get(create).content.decode()
    question = text.index("What does this league play?")
    assert question < text.index('name="name"') and question < text.index('name="abbrev"')
    assert question < text.index('value="soccer_vision"')  # "Start from" follows the answer
    # Each answer offers only its own standard leagues, shown with it, and keeps the answer when
    # "Own league (empty)" reloads the form.
    soccer = text[text.index("data-league-type-soccer-config data-pl-no-submit") :]
    soccer = soccer[: soccer.index('id="id_template_soccer_help"')]
    assert 'value="soccer_vision"' in soccer and "rescue_maze" not in soccer
    assert '<input type="hidden" name="league_type" value="soccer" form="league-template">' in (
        soccer
    )
    initial = host_client.get(f"{create}?league_type=rescue&template=")
    assert initial.context["form"]["league_type"].value() == "rescue"
    rescue_template = host_client.get(f"{create}?template=rescue_maze").context["form"].initial
    assert (rescue_template["league_type"], rescue_template["rescue_subleague"]) == (
        "rescue",
        "maze",
    )

    url = f"{create}?template=soccer_infrared"
    page = host_client.get(url)
    initial = page.context["form"].initial
    assert [initial[k] for k in ("name", "abbrev", "league_type", "table_type")] == [
        "Soccer Infrared",
        "SIR",
        "soccer",
        "2v2",
    ]
    assert '<input type="hidden" name="template" value="soccer_infrared">' in page.content.decode()
    data = _soccer(name="Infrared Cup", abbrev="SIR", table_type="2v2")
    host_client.post(url, {**data, "template": "soccer_infrared"})
    league = tournament.leagues.get()
    assert (league.name, league.abbrev, league.catalog_key, league.table_type) == (
        "Infrared Cup",
        "SIR",
        "soccer_infrared",
        "2v2",
    )
    assert LeagueInspection.objects.filter(league=league).exists()  # as ticking it did

    # Now it is in the tournament: neither it nor one that is coming soon is offered to start from.
    page = host_client.get(url)
    text = page.content.decode()
    assert 'name="template" value="soccer_infrared"' not in text
    assert 'name="template" value="onstage"' not in text
    assert 'name="template" value="soccer_vision"' in text
    assert "name" not in page.context["form"].initial
    assert 'type="hidden" name="template"' not in text  # this page saves an own league
    # A page filled in from it before it was added (another tab) is refused on save.
    response = host_client.post(
        url, {**_soccer(name="Infrared again", abbrev="SIR2"), "template": "soccer_infrared"}
    )
    assert response.status_code == 400
    assert "already in the tournament" in response.content.decode()
    assert tournament.leagues.count() == 1
    # The page it was refused on saves the host's own league and returns to ``next``.
    assert 'type="hidden" name="template"' not in response.content.decode()
    back = _leagues_url(tournament)
    response = host_client.post(f"{create}?next={back}", _soccer(name="Junior Cup", abbrev="JC"))
    assert response["Location"] == back
    own = tournament.leagues.get(abbrev="JC")
    assert own.catalog_key == ""
    assert not LeagueInspection.objects.filter(league=own).exists()


@pytest.mark.sweep
def test_edit_a_league(host_client, league):
    tournament = league.tournament
    edit_url = _league_url("league_edit", league)
    origin = "league_detail"
    back = _league_url(origin, league)
    page = host_client.get(back).content.decode()
    link = html.unescape(re.search(rf'href="({re.escape(edit_url)}\?next=[^"]*)"', page).group(1))
    edit = host_client.get(link).content.decode()
    assert f'href="{back}">Cancel</a>' in edit, origin
    assert "&larr; Back" not in edit, origin  # Cancel already goes back: no second Back link
    response = host_client.post(link, _soccer(name="Renamed", abbrev="IR"))
    assert response["Location"] == back, origin

    LeagueFactory(tournament=tournament, abbrev="VIS")
    response = host_client.post(edit_url, _soccer(name="Renamed", abbrev="VIS"))
    assert response.status_code == 400, "duplicate abbrev"

    assert host_client.post(edit_url, _soccer(name=league.name, abbrev="IR2")).status_code == 302
    league.refresh_from_db()
    assert league.abbrev == "IR2"  # nothing hangs off it yet: the code may still change
    edit_url = _league_url("league_edit", league)
    TeamFactory(league=league)
    assert "In use: 1 team." in host_client.get(edit_url).content.decode()
    assert host_client.post(edit_url, _soccer(name="Renamed 2", abbrev="XX")).status_code == 302
    league.refresh_from_db()
    assert (league.name, league.abbrev) == ("Renamed 2", "IR2")

    stage = StageFactory(league=league)
    report_match(MatchFactory(stage=stage), 1, 0)
    data = _soccer(name=league.name, abbrev=league.abbrev, league_type="rescue")
    response = host_client.post(edit_url, {**data, "rescue_subleague": "line"})
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.league_type == "soccer", "a soccer league with matches cannot become rescue"
    assert (league.points_win, league.points_draw, league.points_loss) == (3, 1, 0)
    assert not league.stages.filter(league_app="rescue").exists()


# --- delete ----------------------------------------------------------------


def test_delete_a_league(host_client, league):
    tournament = league.tournament
    back = _leagues_url(tournament)

    # With teams it is refused.
    team = TeamFactory(league=league)
    refused = host_client.post(_league_url("league_delete", league), {"confirm": "1"})
    assert refused.status_code == 200
    assert "In use: 1 team." in refused.content.decode()
    assert league.teams.filter(pk=team.pk).exists()
    assert host_client.delete(_league_url("league_delete", league)).status_code == 405

    # An empty league goes with one click.
    empty = LeagueFactory(tournament=tournament, abbrev="SV", name="Vision")
    response = host_client.post(_league_url("league_delete", empty))
    assert response["Location"] == back
    assert not tournament.leagues.filter(pk=empty.pk).exists()

    # A league with setup asks first and lists what goes. The page shows no setup yet; a stage
    # added before the click (another organizer) is asked about all the same.
    setup = LeagueFactory(tournament=tournament, abbrev="SO", name="Setup")
    url = _league_url("league_delete", setup)
    assert 'name="confirm"' not in host_client.get(url).content.decode()
    StageFactory(league=setup)
    asked = host_client.post(url, {"next": back})
    assert asked.status_code == 200
    page = asked.content.decode()
    assert "<li>1 stage</li>" in page
    assert '<input type="hidden" name="confirm" value="1">' in page
    assert tournament.leagues.filter(pk=setup.pk).exists()
    response = host_client.post(url, {"next": back, "confirm": "1"})
    assert response["Location"] == back
    assert not tournament.leagues.filter(pk=setup.pk).exists()


# --- detail ----------------------------------------------------------------


@pytest.mark.sweep
def test_detail_page_of_a_soccer_and_a_rescue_league(client_for, tournament, league):
    url = _league_url("league_detail", league)
    assert (
        client_for("referee").get(_league_url("league_detail", league, "NOPE")).status_code == 404
    )
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    anon, host = client_for("anon"), client_for("host")
    assert b"Infrared" in anon.get(_league_url("league_detail", league, abbrev="ir")).content

    # Stages in order, with their links.
    groups = StageFactory(league=league, name="Groups", order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=groups, rr_legs=1)
    StageFactory(league=league, name="Finals", order=2)
    kwargs = {"slug": tournament.slug, "abbrev": "IR", "pk": groups.pk}
    entries_url = reverse("tournament:entry_list", kwargs=kwargs)
    progress_url = reverse("soccer:stage_progress", kwargs=kwargs)
    body = host.get(url).content.decode()
    assert body.index("Groups") < body.index("Finals")
    assert f'href="{entries_url}">Fixtures</a>' in body
    assert "Teams &amp; fixtures" not in body
    assert re.search(rf'href="{progress_url}"[^>]*>\s*Progress\s*</a>', body)
    assert f'<a href="{progress_url}">Groups</a>' in body
    # The public card lists the stage's name and status only (user decision 2026-11-19).
    public = anon.get(url).content.decode()
    assert entries_url not in public
    assert "<summary>More</summary>" not in public
    # "Delete all matches of this stage" shows for a host while an entry is frozen.
    finals = league.stages.get(name="Finals")
    unfreeze = b"Delete all matches of this stage"
    assert unfreeze not in host.get(url).content
    StageEntryFactory(stage=finals, frozen_at=FROZEN)
    assert unfreeze in host.get(url).content
    assert unfreeze not in client_for("referee").get(url).content

    # W-31: once fixtures exist the top-level row action reads "All matches".
    for _ in range(2):
        StageEntryFactory(stage=groups)
    generate_round_robin(groups)
    assert f'href="{entries_url}">All matches</a>' in host.get(url).content.decode()

    # A rescue stage has no empty "More" menu and links to the Rescue stage page.
    rescue = LeagueFactory(
        tournament=tournament,
        abbrev="RSC",
        league_type="rescue",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    rescue_stage = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    body = host.get(_league_url("league_detail", rescue)).content.decode()
    assert "<summary>More</summary>" not in body
    rescue_url = reverse(
        "rescue:stage", kwargs={"slug": tournament.slug, "abbrev": "RSC", "pk": rescue_stage.pk}
    )
    assert f'<a href="{rescue_url}">{rescue_stage.name}</a>' in body

    # A soccer league's stages are made on the Stages step, a rescue league's on its own form,
    # which the soccer committee cannot use.
    series_url = reverse("tournament:stage_series", kwargs={"slug": tournament.slug})
    for role, lg, series_shown in (
        ("host", league, True),
        ("host", rescue, False),
        ("soccer.committee", rescue, False),
    ):
        client = client_for(role)
        page = client.get(_league_url("league_detail", lg)).content.decode()
        create = reverse(
            "rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": lg.abbrev}
        )
        assert (f'{series_url}#series-{lg.abbrev}"' in page) is series_shown, (role, lg)
        assert (create in page) is (lg == rescue and role == "host"), (role, lg)


# --- detail: "Up next" panel -----------------------------------------------


@pytest.mark.sweep
def test_up_next_panel(client_for, public_tournament, stage, monkeypatch):
    league = stage.league
    url = _league_url("league_detail", league)
    anon = client_for("anon")
    soon = timezone.now() + datetime.timedelta(hours=1)
    later = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Late Home"),
        scheduled_start=soon + datetime.timedelta(hours=2),
    )
    sooner = MatchFactory(
        stage=stage, home_team=TeamFactory(league=league, name="Soon Home"), scheduled_start=soon
    )
    tbd = MatchFactory(stage=stage, scheduled_start=None)
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Done Home"),
        status=Match.Status.COMPLETED,
        home_goals=3,
        away_goals=1,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
        scheduled_start=soon,
    )
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Bye Home"),
        away_team=None,
        is_bye=True,
    )

    response = anon.get(url)
    body = response.content.decode()
    assert "Up next" in body
    assert body.index("Soon Home") < body.index("Late Home")
    assert [m.pk for m in response.context["upcoming_matches"]] == [sooner.pk, later.pk, tbd.pk]
    assert "TBD" in body and "Time to be scheduled" in body
    assert "Done Home" not in body and "Bye Home" not in body, "completed and byes are left out"
    # Only scorekeepers get a link to the match edit page.
    assert '<a class="upnext-link" href' not in body
    assert '<div class="upnext-link"' in body
    host_body = client_for("host").get(url).content.decode()
    assert '<a class="upnext-link" href' in host_body
    assert '<div class="upnext-link"' not in host_body

    # Stages are tagged only when the matches span several.
    assert response.context["upcoming_multistage"] is False
    assert '<span class="pill mute">Round 1</span>' not in body
    finals = StageFactory(league=league, name="Finals", order=2)
    MatchFactory(stage=finals, scheduled_start=soon + datetime.timedelta(minutes=30))
    response = anon.get(url)
    assert response.context["upcoming_multistage"] is True
    assert '<span class="pill mute">Finals</span>' in response.content.decode()

    # The list is capped but reports the true total.
    monkeypatch.setattr("core.views.league.UPCOMING_MATCHES_LIMIT", 2)
    response = anon.get(url)
    assert len(response.context["upcoming_matches"]) == 2
    assert response.context["upcoming_total"] == 4
    assert "next 2 of 4" in response.content.decode()

    # Day heads use the tournament's timezone: Sydney is UTC+10 in June, so 13:00Z and 15:00Z
    # fall on different local days.
    public_tournament.timezone = "Australia/Sydney"
    public_tournament.save(update_fields=["timezone"])
    sydney = StageFactory(league=LeagueFactory(tournament=public_tournament, abbrev="SV"))
    for hour in (13, 15):
        start = datetime.datetime(2099, 6, 27, hour, 0, tzinfo=datetime.UTC)
        MatchFactory(stage=sydney, scheduled_start=start)
    body = anon.get(_league_url("league_detail", sydney.league)).content.decode()
    assert body.count("upnext-dayhead") == 2


# --- detail: per-stage fixture summary --------------------------------------

_GENERATORS = {
    STAGE_TYPE_ROUND_ROBIN: generate_round_robin,
    STAGE_TYPE_SINGLE_ELIM: generate_single_elim,
    STAGE_TYPE_SWISS: generate_swiss_round,
}


@pytest.fixture
def fixture_league(public_tournament, league):
    return league


def _stage_with_fixtures(league, stage_type, teams, **config):
    stage = StageFactory(league=league, stage_type=stage_type)
    SoccerStageConfigFactory(stage=stage, **{"third_place_match": False, **config})
    for _ in range(teams):
        StageEntryFactory(stage=stage)
    _GENERATORS[stage_type](stage)
    return stage


@pytest.mark.sweep
def test_detail_fixture_summary_per_stage_and_its_query_count(client_for, fixture_league):
    """Builds ten generated stages (a 16-team bracket among them) to see every summary line."""
    host = client_for("host")
    url = _league_url("league_detail", fixture_league)
    empty = StageFactory(league=fixture_league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=empty, rr_legs=1)
    body = host.get(url).content.decode()
    assert not re.search(r"\d+ matches", body), "no matches, no summary"
    assert not re.search(r"\d+ rounds?", body)

    # R16 codes carry two colons ("prefix:R16:i"); each must not become its own round.
    _stage_with_fixtures(fixture_league, STAGE_TYPE_SINGLE_ELIM, 16, se_bracket_size=16)
    # Odd n: a 5-team single-leg round robin has 5 Berger rounds, not 4.
    _stage_with_fixtures(fixture_league, STAGE_TYPE_ROUND_ROBIN, 5, rr_legs=1)
    third = _stage_with_fixtures(
        fixture_league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4, third_place_match=True
    )
    assert third.matches.filter(code__endswith=":3RD").exists()
    _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 5, swiss_rounds=3)  # a bye per round
    rr = _stage_with_fixtures(fixture_league, STAGE_TYPE_ROUND_ROBIN, 4, rr_legs=1)
    with unlogged_writes("test data: a config edit after generation"):
        SoccerStageConfig.objects.filter(stage=rr).update(rr_legs=2)
    for fmt, size, teams in (("page_playoff", 3, 3), ("final_third", 4, 4)):
        _stage_with_fixtures(
            fixture_league,
            STAGE_TYPE_SINGLE_ELIM,
            teams,
            se_bracket_size=size,
            knockout_format=fmt,
            third_place_match=size == 4,
        )

    response = host.get(url)
    body = response.content.decode()
    assert "15 matches · 4 rounds" in body
    assert "10 matches · 5 rounds" in body
    assert "4 matches · 2 rounds" in body, "SF1, SF2, F and 3RD: two rounds, not three"
    # Swiss counts every planned round, and leaves byes out.
    assert body.count("2 of 6 matches · round 1 of 3") == 2
    # The round count is the generated one, not the edited config's.
    assert "6 matches · 3 rounds" in body
    assert "6 rounds" not in body
    # Only the non-bracket knockouts carry a format pill.
    assert "Knockout · Page playoff" in body and "Knockout · Final and third place" in body
    assert body.count("Knockout ·") == 2

    def add_stages():
        _stage_with_fixtures(fixture_league, STAGE_TYPE_ROUND_ROBIN, 3, rr_legs=1)
        _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)

    counts = []
    for step in range(3):
        with CaptureQueriesContext(connection) as queries:
            host.get(url)
        counts.append(len(queries))
        if step < 2:
            add_stages()
    # A stage adds no query of its own (some one-off ones appear with the first of a kind).
    assert counts[-1] == counts[-2], counts


@pytest.mark.sweep
def test_a_featured_knockout_shows_the_ranking_not_a_points_table(client_for, fixture_league):
    host = client_for("host")
    url = _league_url("league_detail", fixture_league)
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_SINGLE_ELIM, 2, se_bracket_size=2)
    body = host.get(url).content.decode()
    assert "Full ranking" not in body and "Full standings" not in body
    report_match(stage.matches.get(), 2, 0)
    body = host.get(url).content.decode()
    assert "Final ranking" in body and "Full ranking" in body
    assert "Won the final" in body
    assert "Full standings" not in body


def _flags(response):
    """``(name, row links to Final ranking)`` per stage row."""
    return [
        (s.name, s.next_step is not None and s.next_step.step == "publish_final_ranking")
        for s in response.context["stages"]
    ]


@pytest.mark.sweep
def test_final_ranking_is_offered_only_on_a_finished_last_stage_and_only_to_hosts(
    client_for, public_tournament, stage
):
    url = _league_url("league_detail", stage.league)
    host = client_for("host")

    def offered():
        response = host.get(url)
        flags = _flags(response)
        assert ("Publish the final ranking →" in response.content.decode()) is flags[-1][1]
        return flags

    assert offered() == [(stage.name, False)], "no matches"
    cancelled = MatchFactory(stage=stage)
    report_match(cancelled, None, None, status=Match.Status.CANCELLED)
    assert offered() == [(stage.name, False)], "only cancelled matches"
    open_match = MatchFactory(stage=stage)
    assert offered() == [(stage.name, False)], "a match is still to play"
    report_match(open_match, 1, 0)
    assert offered() == [(stage.name, True)], "every match finished"
    body = client_for("referee").get(url).content.decode()
    assert "Publish the final ranking" not in body
    later = StageFactory(league=stage.league, name="Later", order=stage.order + 1)
    assert _flags(host.get(url)) == [(stage.name, False), (later.name, False)]


# --- detail: multi-round Swiss (#372) ----------------------------------------


def _report_all(stage):
    # Rows planned ahead have no teams yet: nothing to report.
    for match in stage.matches.filter(
        is_bye=False,
        status=Match.Status.SCHEDULED,
        home_team__isnull=False,
        away_team__isnull=False,
    ):
        report_match(match, 1, 0)


def _next_round_link(stage):
    return reverse(
        "tournament:stage_next_round_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _steps(response):
    return {
        s.name: (s.next_step.step, s.next_step.title) if s.next_step else None
        for s in response.context["stages"]
    }


@pytest.mark.sweep
def test_swiss_offers_its_next_round_until_every_round_is_reported(client_for, fixture_league):
    """Plays a 4-team Swiss through three rounds (the heaviest page of the file: why it takes seconds)."""
    host = client_for("host")
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    stage.name = "Swiss"
    stage.save(update_fields=["name"])
    _report_all(stage)
    url = _league_url("league_detail", fixture_league)

    response = host.get(url)
    body = response.content.decode()
    assert _steps(response) == {"Swiss": ("swiss_round", "Generate round 2 of 3")}
    assert "● Round 1 of 3 done" in body
    assert "Complete" not in body
    assert "2 of 6 matches · round 1 of 3" in body
    assert _next_round_link(stage) in body
    # The link opens the same confirm page as Progress, ready to run.
    confirm = host.get(_next_round_link(stage))
    assert confirm.context["plan"].can_run
    assert confirm.context["plan"].target_round_index == 2
    response = client_for("referee").get(url)
    assert _steps(response) == {"Swiss": None}
    assert _next_round_link(stage) not in response.content.decode()

    # Without the stage's round count the Swiss is not complete after round 1.
    SoccerStageConfig.objects.filter(stage=stage).delete()
    response = host.get(url)
    body = response.content.decode()
    assert _steps(response) == {"Swiss": None}
    assert "Complete" not in body
    assert "Rounds unknown" in body
    # The stages panel (the calendar's pick lists below it say "None" for an empty pick).
    assert "None" not in body.split('id="stages-panel"')[1].split('id="league-calendar"')[0]
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)

    # With a finals stage after it the advance stays possible, but only as a plain link.
    finals = StageFactory(
        league=fixture_league,
        name="Finals",
        order=stage.order + 1,
        stage_type=STAGE_TYPE_SINGLE_ELIM,
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=stage)
    response = host.get(url)
    assert _steps(response) == {"Swiss": ("swiss_round", "Generate round 2 of 3"), "Finals": None}
    assert "Advance to Finals now" in response.content.decode()

    generate_swiss_round(stage)  # round 2 in progress: no next step
    response = host.get(url)
    body = response.content.decode()
    assert _steps(response) == {"Swiss": None, "Finals": None}
    assert "● 2/6 done" in body
    assert "4 of 6 matches · round 2 of 3" in body

    _report_all(stage)
    generate_swiss_round(stage)
    _report_all(stage)
    response = host.get(url)
    body = response.content.decode()
    assert _steps(response) == {"Swiss": ("advance", "Advance to Finals"), "Finals": None}
    assert "● Complete" in body
    assert "6 of 6 matches · round 3 of 3" in body
    assert _next_round_link(stage) not in body
    assert "Advance to Finals now" not in body


@pytest.mark.sweep
def test_swiss_with_every_round_cancelled_offers_the_next_round(client_for, fixture_league):
    """A second Swiss league with its own world: the default run keeps the main Swiss walk."""
    host = client_for("host")
    # A round whose matches are all cancelled offers the next round; a stage with every match
    # cancelled shows no results, not complete.
    other = LeagueFactory(tournament=fixture_league.tournament, abbrev="SV", name="Vision")
    cancelled = _stage_with_fixtures(other, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    with unlogged_writes("test data: every match of the round is cancelled"):
        cancelled.matches.filter(is_bye=False).update(status=Match.Status.CANCELLED)
    other_url = _league_url("league_detail", other)
    response = host.get(other_url)
    assert _steps(response) == {cancelled.name: ("swiss_round", "Generate round 2 of 3")}
    assert "● Round 1 of 3 done" in response.content.decode()
    assert host.get(_next_round_link(cancelled)).context["plan"].can_run
    with unlogged_writes("test data: a one-round Swiss"):
        SoccerStageConfig.objects.filter(stage=cancelled).update(swiss_rounds=1)
    response = host.get(other_url)
    body = response.content.decode()
    assert "No results" in body
    assert "Complete" not in body
    assert _steps(response) == {cancelled.name: None}


def test_source_without_results_offers_no_advance_step_and_says_why(client_for, fixture_league):
    groups = StageFactory(league=fixture_league, name="Groups", order=1)
    for _ in range(4):
        StageEntryFactory(stage=groups)
    finals = StageFactory(
        league=fixture_league, name="Finals", order=2, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=groups)
    response = client_for("host").get(_league_url("league_detail", fixture_league))
    assert _steps(response) == {"Groups": None, "Finals": None}
    assert 'data-advance-reason="source_no_results"' in response.content.decode()
