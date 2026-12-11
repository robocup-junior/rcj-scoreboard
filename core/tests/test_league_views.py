"""League list / detail / create / edit / delete views."""

import datetime
import html
import json
import re

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from core.views.league import UPCOMING_MATCHES_LIMIT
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
from soccer.tests.scheduling_helpers import at, scheduled_match
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access, give_permission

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


def _list_url(tournament):
    return reverse("tournament:league_list", kwargs={"slug": tournament.slug})


def _create_url(tournament):
    return reverse("tournament:league_create", kwargs={"slug": tournament.slug})


# --- list ------------------------------------------------------------------


# The league list is for linked people only (core.mixins.PUBLIC_PAGES): a referee is the low role.
@pytest.mark.parametrize(("role", "chrome"), [("referee", False), ("host", True)])
def test_list_shows_leagues_and_host_chrome(client_for, public_tournament, league, role, chrome):
    body = client_for(role).get(_list_url(public_tournament)).content
    assert b"Infrared" in body
    assert (b"Add league" in body) is chrome


def test_list_orders_leagues_by_order_field(host_client, public_tournament):
    for abbrev, name, order in [("Z", "Zed", 3), ("A", "Alpha", 1), ("M", "Mid", 2)]:
        LeagueFactory(tournament=public_tournament, abbrev=abbrev, name=name, order=order)
    body = host_client.get(_list_url(public_tournament)).content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")


def test_add_league_is_the_one_way_to_add_and_the_picker_is_not_linked(client_for, tournament):
    url = reverse("tournament:league_list", kwargs={"slug": tournament.slug})
    body = client_for("host").get(url).content.decode()
    primary = re.findall(r'<a class="[^"]*\bbtn-primary\b[^"]*"\s+href="([^"?]+)', body)
    assert _create_url(tournament) in primary
    assert reverse("tournament:league_select", kwargs={"slug": tournament.slug}) not in body
    assert _create_url(tournament) not in client_for("scorer").get(url).content.decode()


# --- host-only pages -------------------------------------------------------


def test_committee_edits_but_cannot_delete_a_league(client, public_tournament, league):
    committee = UserFactory()
    give_permission(committee, public_tournament, "soccer.committee")
    client.force_login(committee)
    delete = _league_url("league_delete", league)
    assert client.get(_league_url("league_edit", league)).status_code == 200
    assert client.get(delete).status_code == 403
    assert client.post(delete, {"confirm": "1"}).status_code == 403
    assert public_tournament.leagues.filter(pk=league.pk).exists()
    detail = client.get(_league_url("league_detail", league)).content.decode()
    assert _league_url("league_edit", league) in detail
    assert delete not in detail


# --- create / edit ---------------------------------------------------------


def test_create_uppercases_abbrev_and_appends_order(host_client, tournament):
    response = host_client.post(_create_url(tournament), _soccer(name="Infrared", abbrev="ir"))
    league = tournament.leagues.get()
    assert (league.name, league.abbrev, league.order) == ("Infrared", "IR", 1)
    assert response["Location"] == _league_url("league_detail", league)

    host_client.post(_create_url(tournament), _soccer(name="Third", abbrev="THIRD"))
    LeagueFactory(tournament=tournament, order=5)
    host_client.post(_create_url(tournament), _soccer(name="Last", abbrev="LAST"))
    assert tournament.leagues.get(abbrev="THIRD").order == 2
    assert tournament.leagues.get(abbrev="LAST").order == 6


def test_create_duplicate_abbrev_re_renders(host_client, league):
    response = host_client.post(_create_url(league.tournament), _soccer(name="IR 2", abbrev="IR"))
    assert response.status_code == 400
    assert league.tournament.leagues.count() == 1


def test_create_rescue_league_requires_subleague(host_client, tournament):
    response = host_client.post(_create_url(tournament), _rescue(subleague=""))
    assert response.status_code == 400
    assert "rescue_subleague" in response.context["form"].errors
    assert not tournament.leagues.exists()


@pytest.mark.parametrize(
    "subleague, main_type",
    [
        ("simulation", "simulation"),
    ],
)
def test_create_rescue_league_provisions_the_main_stage(
    host_client, tournament, subleague, main_type
):
    assert host_client.post(_create_url(tournament), _rescue(subleague)).status_code == 302
    league = tournament.leagues.get(abbrev="RL")
    assert league.rescue_config.subleague == subleague
    assert list(
        league.stages.order_by("order").values_list("name", "stage_type", "league_app")
    ) == [("Main competition", main_type, "rescue")]


def test_create_soccer_league_provisions_no_stages(host_client, tournament):
    host_client.post(_create_url(tournament), _soccer(name="Infrared", abbrev="IR"))
    assert not tournament.leagues.get(abbrev="IR").stages.exists()


def test_add_league_from_a_template_fills_the_form_and_keeps_the_hosts_edits(
    host_client, tournament
):
    url = f"{_create_url(tournament)}?template=soccer_infrared"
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


def test_a_rescue_template_fills_in_its_subleague(host_client, tournament):
    initial = (
        host_client.get(f"{_create_url(tournament)}?template=rescue_maze").context["form"].initial
    )
    assert (initial["league_type"], initial["rescue_subleague"]) == ("rescue", "maze")


def test_add_league_as_an_own_league_starts_empty_and_returns_to_next(host_client, tournament):
    back = _list_url(tournament)
    url = f"{_create_url(tournament)}?next={back}"
    assert "name" not in host_client.get(url).context["form"].initial
    response = host_client.post(url, _soccer(name="Junior Cup", abbrev="JC"))
    assert response["Location"] == back
    league = tournament.leagues.get()
    assert (league.name, league.catalog_key) == ("Junior Cup", "")
    assert not LeagueInspection.objects.filter(league=league).exists()


def test_a_standard_league_already_in_the_tournament_cannot_be_added_twice(host_client, tournament):
    LeagueFactory(tournament=tournament, name="Soccer Infrared", abbrev="SIR")
    url = f"{_create_url(tournament)}?template=soccer_infrared"
    page = host_client.get(url)
    text = page.content.decode()
    # Neither an added league nor one that is coming soon is offered to start from.
    assert 'name="template" value="soccer_infrared"' not in text
    assert 'name="template" value="onstage"' not in text
    assert 'name="template" value="soccer_vision"' in text
    assert "name" not in page.context["form"].initial
    assert 'type="hidden" name="template"' not in text  # this page saves an own league
    # A page filled in from it before it was added (another tab) is refused on save.
    data = _soccer(name="Infrared again", abbrev="SIR2")
    response = host_client.post(url, {**data, "template": "soccer_infrared"})
    assert response.status_code == 400
    assert "already in the tournament" in response.content.decode()
    assert tournament.leagues.count() == 1
    # The page it was refused on saves the host's own league.
    assert 'type="hidden" name="template"' not in response.content.decode()
    assert host_client.post(url, _soccer(name="Junior Cup", abbrev="JC")).status_code == 302
    assert tournament.leagues.get(abbrev="JC").catalog_key == ""


@pytest.mark.parametrize("origin", ["league_list", "league_detail"])
def test_edit_cancel_and_save_return_to_the_page_it_was_opened_from(host_client, league, origin):
    back = _list_url(league.tournament) if origin == "league_list" else _league_url(origin, league)
    page = host_client.get(back).content.decode()
    link = html.unescape(re.search(r'href="([^"]*/edit/\?next=[^"]*)"', page).group(1))
    edit = host_client.get(link).content.decode()
    assert f'href="{back}">Cancel</a>' in edit
    assert "&larr; Back" not in edit  # Cancel already goes back: no second Back link
    response = host_client.post(link, _soccer(name="Renamed", abbrev="IR"))
    assert response["Location"] == back


def test_edit_duplicate_abbrev_re_renders(host_client, league):
    LeagueFactory(tournament=league.tournament, abbrev="VIS")
    url = _league_url("league_edit", league)
    assert host_client.post(url, _soccer(name="Renamed", abbrev="VIS")).status_code == 400


def test_edit_cannot_turn_a_soccer_league_with_matches_into_rescue(host_client, stage):
    league = stage.league
    report_match(MatchFactory(stage=stage), 1, 0)
    url = _league_url("league_edit", league)
    data = _soccer(name=league.name, abbrev=league.abbrev, league_type="rescue")
    response = host_client.post(url, {**data, "rescue_subleague": "line"})
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.league_type == "soccer"
    assert (league.points_win, league.points_draw, league.points_loss) == (3, 1, 0)
    assert not league.stages.filter(league_app="rescue").exists()
    assert host_client.get(_league_url("league_detail", league)).status_code == 200


def test_edit_keeps_rescue_subleague_and_stage_types(host_client, tournament):
    host_client.post(_create_url(tournament), _rescue("line"))
    league = tournament.leagues.get(abbrev="RL")
    url = _league_url("league_edit", league)
    assert host_client.get(url).status_code == 200
    data = {**_soccer(name="Rescue Line 2", abbrev="RL"), "rescue_subleague": "maze"}
    assert host_client.post(url, data).status_code == 302
    league.refresh_from_db()
    assert (league.name, league.league_type) == ("Rescue Line 2", "rescue")
    assert league.points_win is None
    assert league.rescue_config.subleague == "line"
    assert league.stages.get(name="Main competition").stage_type == "line"


# --- delete ----------------------------------------------------------------


def _row_html(html, league):
    """The Leagues page row of ``league`` (up to the next row)."""
    return html.split(f'data-pk="{league.pk}"', 1)[1].split("data-pk=", 1)[0]


def test_the_leagues_page_turns_delete_off_with_the_reason_while_a_league_has_teams(
    host_client, league
):
    TeamFactory(league=league)
    free = LeagueFactory(tournament=league.tournament, abbrev="SV", name="Vision")
    html = host_client.get(_list_url(league.tournament)).content.decode()
    busy = _row_html(html, league)
    assert re.search(r"<button[^>]*disabled[^>]*>Delete</button>", busy)
    assert "In use: 1 team." in busy
    assert _league_url("league_delete", league) not in html
    assert f'action="{_league_url("league_delete", free)}"' in _row_html(html, free)


def test_deleting_an_empty_league_takes_one_click_and_returns_to_the_leagues_page(
    host_client, league
):
    back = _list_url(league.tournament)
    response = host_client.post(_league_url("league_delete", league), {"next": back})
    assert response["Location"] == back
    assert not league.tournament.leagues.exists()


def test_deleting_a_league_with_setup_asks_first_and_lists_what_goes(host_client, league):
    StageFactory(league=league)
    url = _league_url("league_delete", league)
    asked = host_client.post(url, {"next": _list_url(league.tournament)})
    assert asked.status_code == 200
    page = asked.content.decode()
    assert "<li>1 stage</li>" in page
    assert '<input type="hidden" name="confirm" value="1">' in page
    assert league.tournament.leagues.exists()
    response = host_client.post(url, {"next": _list_url(league.tournament), "confirm": "1"})
    assert response["Location"] == _list_url(league.tournament)
    assert not league.tournament.leagues.exists()


def test_setup_added_after_the_delete_page_loaded_is_asked_about(host_client, league):
    url = _league_url("league_delete", league)
    assert 'name="confirm"' not in host_client.get(url).content.decode()  # no setup shown
    StageFactory(league=league)  # another organizer adds a stage before the click
    asked = host_client.post(url, {"next": _list_url(league.tournament)})
    assert "<li>1 stage</li>" in asked.content.decode()
    assert league.tournament.leagues.exists()


def test_delete_refuses_league_with_teams(host_client, league):
    team = TeamFactory(league=league)
    response = host_client.post(_league_url("league_delete", league), {"confirm": "1"})
    assert response.status_code == 200
    assert "In use: 1 team." in response.content.decode()
    assert league.teams.filter(pk=team.pk).exists()


def test_delete_rejects_http_delete(host_client, league):
    assert host_client.delete(_league_url("league_delete", league)).status_code == 405
    assert league.tournament.leagues.exists()


# --- detail ----------------------------------------------------------------


def test_detail_visibility(client_for, league):
    url = _league_url("league_detail", league)
    assert_access(client_for, url, anon="login", scorer=200)
    assert (
        client_for("referee").get(_league_url("league_detail", league, "NOPE")).status_code == 404
    )


def test_detail_lowercase_abbrev_resolves(client, public_tournament, league):
    response = client.get(_league_url("league_detail", league, abbrev="ir"))
    assert b"Infrared" in response.content


def test_detail_lists_stages_in_order_with_links(host_client, public_tournament, league):
    groups = StageFactory(league=league, name="Groups", order=1)
    StageFactory(league=league, name="Finals", order=2)
    body = host_client.get(_league_url("league_detail", league)).content.decode()
    assert body.index("Groups") < body.index("Finals")
    assert ">Fixtures</a>" in body
    assert "Teams &amp; fixtures" not in body
    entries_url = reverse(
        "tournament:entry_list",
        kwargs={"slug": public_tournament.slug, "abbrev": "IR", "pk": groups.pk},
    )
    assert entries_url in body


@pytest.mark.parametrize("with_fixtures", [False, True])
def test_detail_teams_and_fixtures_link_becomes_all_matches_once_fixtures_exist(
    host_client, fixture_league, with_fixtures
):
    stage = StageFactory(league=fixture_league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    if with_fixtures:
        for _ in range(2):
            StageEntryFactory(stage=stage)
        generate_round_robin(stage)
    entries_url = reverse(
        "tournament:entry_list",
        kwargs={"slug": fixture_league.tournament.slug, "abbrev": "IR", "pk": stage.pk},
    )
    # The public card lists the stage's name and status only (user decision 2026-11-19).
    public = Client().get(_league_url("league_detail", fixture_league)).content.decode()
    assert entries_url not in public
    assert "<summary>More</summary>" not in public
    # W-31: the fixtures link is a labelled top-level row action, not one hidden under "More".
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    label = "All matches" if with_fixtures else "Fixtures"
    assert f'href="{entries_url}">{label}</a>' in body


def test_detail_rescue_stage_has_no_empty_more_menu(host_client, tournament):
    rescue = LeagueFactory(
        tournament=tournament,
        abbrev="RL",
        league_type="rescue",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    stage = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    body = host_client.get(_league_url("league_detail", rescue)).content.decode()
    assert "<summary>More</summary>" not in body
    # The stage name links to the Rescue stage page, not to a soccer one.
    url = reverse(
        "rescue:stage", kwargs={"slug": tournament.slug, "abbrev": rescue.abbrev, "pk": stage.pk}
    )
    assert f'<a href="{url}">{stage.name}</a>' in body


def test_detail_stage_create_link_matches_league_type(host_client, tournament, league):
    rescue = LeagueFactory(
        tournament=tournament,
        abbrev="RSC",
        league_type="rescue",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    for lg, shown, hidden in (
        (league, "tournament:stage_create", "rescue:stage_create"),
        (rescue, "rescue:stage_create", "tournament:stage_create"),
    ):
        html = host_client.get(_league_url("league_detail", lg)).content.decode()
        kwargs = {"slug": tournament.slug, "abbrev": lg.abbrev}
        assert reverse(shown, kwargs=kwargs) in html
        assert reverse(hidden, kwargs=kwargs) not in html


@pytest.mark.parametrize(
    ("role", "frozen", "shown"),
    [
        ("host", False, False),
        ("host", True, True),
        ("referee", True, False),
    ],
)
def test_detail_unfreeze_button(client_for, public_tournament, stage, role, frozen, shown):
    if frozen:
        StageEntryFactory(stage=stage, frozen_at=FROZEN)
    body = client_for(role).get(_league_url("league_detail", stage.league)).content
    assert (b"Unlock the team list" in body) is shown


# --- detail: "Up next" panel -----------------------------------------------


@pytest.fixture
def soon():
    return timezone.now() + datetime.timedelta(hours=1)


def test_up_next_lists_scheduled_matches_soonest_first(client, public_tournament, stage, soon):
    league = stage.league
    later = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Late Home"),
        scheduled_start=soon + datetime.timedelta(hours=2),
    )
    sooner = MatchFactory(
        stage=stage, home_team=TeamFactory(league=league, name="Soon Home"), scheduled_start=soon
    )
    tbd = MatchFactory(stage=stage, scheduled_start=None)
    response = client.get(_league_url("league_detail", league))
    body = response.content.decode()
    assert "Up next" in body
    assert body.index("Soon Home") < body.index("Late Home")
    assert [m.pk for m in response.context["upcoming_matches"]] == [sooner.pk, later.pk, tbd.pk]
    assert "TBD" in body
    assert "Time to be scheduled" in body


def test_up_next_excludes_completed_and_byes(client, public_tournament, stage, soon):
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Done Home"),
        status=Match.Status.COMPLETED,
        home_goals=3,
        away_goals=1,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
        scheduled_start=soon,
    )
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Bye Home"),
        away_team=None,
        is_bye=True,
    )
    response = client.get(_league_url("league_detail", stage.league))
    assert list(response.context["upcoming_matches"]) == []
    assert b"Done Home" not in response.content
    assert b"Bye Home" not in response.content


def test_up_next_is_capped_but_reports_the_true_total(client, public_tournament, stage, soon):
    total = UPCOMING_MATCHES_LIMIT + 3
    for i in range(total):
        MatchFactory(stage=stage, scheduled_start=soon + datetime.timedelta(minutes=i))
    response = client.get(_league_url("league_detail", stage.league))
    assert len(response.context["upcoming_matches"]) == UPCOMING_MATCHES_LIMIT
    assert response.context["upcoming_total"] == total
    assert f"next {UPCOMING_MATCHES_LIMIT} of {total}" in response.content.decode()


def test_up_next_tags_stages_only_when_spanning_several(client, public_tournament, league, soon):
    MatchFactory(
        stage=StageFactory(league=league, name="Group Stage", order=1), scheduled_start=soon
    )
    response = client.get(_league_url("league_detail", league))
    assert response.context["upcoming_multistage"] is False
    assert '<span class="pill mute">Group Stage</span>' not in response.content.decode()

    finals = StageFactory(league=league, name="Finals", order=2)
    MatchFactory(stage=finals, scheduled_start=soon + datetime.timedelta(minutes=30))
    response = client.get(_league_url("league_detail", league))
    assert response.context["upcoming_multistage"] is True
    assert '<span class="pill mute">Finals</span>' in response.content.decode()


@pytest.mark.parametrize(("role", "linked"), [("anon", False), ("host", True)])
def test_up_next_links_to_match_edit_for_scorekeepers(
    client_for, public_tournament, stage, soon, role, linked
):
    MatchFactory(stage=stage, scheduled_start=soon)
    body = client_for(role).get(_league_url("league_detail", stage.league)).content.decode()
    assert ('<a class="upnext-link" href' in body) is linked
    assert ('<div class="upnext-link"' in body) is not linked


def test_up_next_day_heads_use_the_tournament_timezone(client, public_tournament, stage):
    # Sydney is UTC+10 in June: 13:00Z and 15:00Z fall on different local days.
    public_tournament.timezone = "Australia/Sydney"
    public_tournament.save(update_fields=["timezone"])
    for hour in (13, 15):
        start = datetime.datetime(2026, 6, 27, hour, 0, tzinfo=datetime.UTC)
        MatchFactory(stage=stage, scheduled_start=start)
    body = client.get(_league_url("league_detail", stage.league)).content.decode()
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


@pytest.mark.parametrize(
    ("stage_type", "teams", "config", "matches", "rounds"),
    [
        # R16 codes carry two colons ("prefix:R16:i"); each must not become its own round.
        (STAGE_TYPE_SINGLE_ELIM, 16, {"se_bracket_size": 16}, 15, 4),
        # Odd n: a 5-team single-leg round robin has 5 Berger rounds, not 4.
        (STAGE_TYPE_ROUND_ROBIN, 5, {"rr_legs": 1}, 10, 5),
    ],
)
def test_fixture_summary_counts(
    host_client, fixture_league, stage_type, teams, config, matches, rounds
):
    _stage_with_fixtures(fixture_league, stage_type, teams, **config)
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    assert f"{matches} matches" in body
    assert re.search(rf"\b{rounds} rounds?\b", body)


def test_single_elim_round_count_folds_the_third_place_match_into_the_final(
    host_client, fixture_league
):
    stage = _stage_with_fixtures(
        fixture_league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4, third_place_match=True
    )
    assert stage.matches.filter(code__endswith=":3RD").exists()
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    # SF1, SF2, F and 3RD: two rounds, not three.
    assert "4 matches · 2 rounds" in body


def test_swiss_fixture_summary_counts_every_planned_round(host_client, fixture_league):
    _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    assert "2 of 6 matches · round 1 of 3" in body
    assert "● 0/6 done" in body


def test_swiss_planned_matches_leave_out_byes(host_client, fixture_league):
    _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 5, swiss_rounds=3)
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    assert "2 of 6 matches · round 1 of 3" in body


def test_fixture_summary_absent_without_matches(client, public_tournament, stage):
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    body = client.get(_league_url("league_detail", stage.league)).content.decode()
    assert not re.search(r"\d+ matches", body)
    assert not re.search(r"\d+ rounds?", body)


def test_rr_round_count_ignores_later_config_edits(host_client, fixture_league):
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_ROUND_ROBIN, 4, rr_legs=1)
    with unlogged_writes("test data: a config edit after generation"):
        SoccerStageConfig.objects.filter(stage=stage).update(rr_legs=2)
    body = host_client.get(_league_url("league_detail", fixture_league)).content
    assert b"6 matches" in body
    assert b"3 rounds" in body
    assert b"6 rounds" not in body


def test_detail_query_count_does_not_grow_per_stage(host_client, fixture_league):
    # The fixture summary sits on the full card: a host's (the public card has no Fixtures).
    url = _league_url("league_detail", fixture_league)

    def add_stages():
        _stage_with_fixtures(fixture_league, STAGE_TYPE_ROUND_ROBIN, 4, rr_legs=1)
        _stage_with_fixtures(fixture_league, STAGE_TYPE_SINGLE_ELIM, 4, se_bracket_size=4)
        _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)

    add_stages()
    host_client.get(url)  # warm the per-session caches
    with CaptureQueriesContext(connection) as three:
        host_client.get(url)
    add_stages()
    add_stages()
    with CaptureQueriesContext(connection) as nine:
        response = host_client.get(url)
    assert len(nine) == len(three), (len(three), len(nine))
    for phrase in (b"6 matches", b"3 matches", b"2 of 6 matches"):
        assert phrase in response.content


def _next_stage_link(stage):
    return reverse(
        "tournament:stage_create_next",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _flags(response):
    """``(name, row links to Final ranking)`` per stage row."""
    return [
        (s.name, s.next_step is not None and s.next_step.step == "publish_final_ranking")
        for s in response.context["stages"]
    ]


@pytest.mark.parametrize(
    ("statuses", "offered"),
    [
        ((Match.Status.COMPLETED,), True),
        ((Match.Status.COMPLETED, Match.Status.SCHEDULED), False),
        ((Match.Status.CANCELLED,), False),
        ((), False),
    ],
)
def test_final_ranking_is_offered_on_a_finished_last_stage(host_client, stage, statuses, offered):
    for status in statuses:
        match = MatchFactory(stage=stage)
        if status != Match.Status.SCHEDULED:
            goals = (1, 0) if status == Match.Status.COMPLETED else (None, None)
            report_match(match, *goals, status=status)
    response = host_client.get(_league_url("league_detail", stage.league))
    assert _flags(response) == [(stage.name, offered)]
    body = response.content.decode()
    assert ("Publish the final ranking →" in body) is offered
    # Adding a stage after it is a secondary link under More, never the primary step.
    assert (_next_stage_link(stage) in body) is offered
    assert "Generate next stage<" not in body


def test_final_ranking_is_only_for_the_last_stage(host_client, stage):
    report_match(MatchFactory(stage=stage), 1, 0)
    later = StageFactory(league=stage.league, name="Later", order=stage.order + 1)
    response = host_client.get(_league_url("league_detail", stage.league))
    assert _flags(response) == [(stage.name, False), (later.name, False)]


def test_final_ranking_and_add_stage_are_hidden_from_non_hosts(
    client_for, public_tournament, stage
):
    report_match(MatchFactory(stage=stage), 1, 0)
    for role in ("referee", "viewer", "anon"):
        response = client_for(role).get(_league_url("league_detail", stage.league))
        assert _next_stage_link(stage) not in response.content.decode(), role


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


@pytest.fixture
def swiss_after_round_1(fixture_league):
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    stage.name = "Swiss"
    stage.save(update_fields=["name"])
    _report_all(stage)
    return stage


def test_swiss_with_rounds_left_is_not_complete_and_offers_the_next_round(
    host_client, swiss_after_round_1
):
    stage = swiss_after_round_1
    response = host_client.get(_league_url("league_detail", stage.league))
    body = response.content.decode()
    assert _steps(response) == {"Swiss": ("swiss_round", "Generate round 2 of 3")}
    assert "● Round 1 of 3 done" in body
    assert "Complete" not in body
    assert "2 of 6 matches · round 1 of 3" in body
    assert _next_round_link(stage) in body
    # Ending early is a plain link under "More", never the primary step.
    assert body.count(_next_stage_link(stage)) == 1
    assert "Generate next stage now" in body
    # The link opens the same confirm page as Progress, ready to run.
    confirm = host_client.get(_next_round_link(stage))
    assert confirm.context["plan"].can_run
    assert confirm.context["plan"].target_round_index == 2
    # Without the stage's round count the Swiss is not complete after round 1.
    SoccerStageConfig.objects.filter(stage=stage).delete()
    response = host_client.get(_league_url("league_detail", stage.league))
    body = response.content.decode()
    assert _steps(response) == {"Swiss": None}
    assert "Complete" not in body
    assert "Rounds unknown" in body
    # The stages panel (the calendar's pick lists below it say "None" for an empty pick).
    assert "None" not in body.split('id="stages-panel"')[1].split('id="league-calendar"')[0]
    assert _next_stage_link(stage) not in body


def test_swiss_round_in_progress_offers_no_next_step(host_client, swiss_after_round_1):
    stage = swiss_after_round_1
    generate_swiss_round(stage)
    response = host_client.get(_league_url("league_detail", stage.league))
    body = response.content.decode()
    assert _steps(response) == {"Swiss": None}
    assert "● 2/6 done" in body
    assert "4 of 6 matches · round 2 of 3" in body
    # With a round scheduled, ending the stage early is not offered.
    assert "Generate next stage now" not in body
    assert _next_stage_link(stage) not in body


def test_swiss_round_with_only_cancelled_matches_offers_the_next_round(host_client, fixture_league):
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=3)
    with unlogged_writes("test data: every match of the round is cancelled"):
        stage.matches.filter(is_bye=False).update(status=Match.Status.CANCELLED)
    response = host_client.get(_league_url("league_detail", stage.league))
    assert _steps(response) == {stage.name: ("swiss_round", "Generate round 2 of 3")}
    assert "● Round 1 of 3 done" in response.content.decode()
    assert host_client.get(_next_round_link(stage)).context["plan"].can_run


def test_swiss_is_complete_once_every_round_is_reported(host_client, swiss_after_round_1):
    stage = swiss_after_round_1
    for _ in range(2):
        generate_swiss_round(stage)
        _report_all(stage)
    response = host_client.get(_league_url("league_detail", stage.league))
    body = response.content.decode()
    assert _steps(response) == {"Swiss": ("publish_final_ranking", "Publish the final ranking")}
    assert "● Complete" in body
    assert "6 of 6 matches · round 3 of 3" in body
    assert _next_round_link(stage) not in body
    # With a finals stage after it, the finished Swiss offers the advance.
    finals = StageFactory(
        league=stage.league, name="Finals", order=stage.order + 1, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=stage)
    response = host_client.get(_league_url("league_detail", stage.league))
    assert _steps(response) == {"Swiss": ("advance", "Advance to Finals"), "Finals": None}
    assert "Advance to Finals now" not in response.content.decode()


def test_fully_cancelled_stage_shows_no_results_not_complete(host_client, fixture_league):
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_SWISS, 4, swiss_rounds=1)
    with unlogged_writes("test data: every match of the round is cancelled"):
        stage.matches.filter(is_bye=False).update(status=Match.Status.CANCELLED)
    response = host_client.get(_league_url("league_detail", stage.league))
    body = response.content.decode()
    assert "No results" in body
    assert "Complete" not in body
    assert _steps(response) == {stage.name: None}
    assert _next_stage_link(stage) not in body


def test_swiss_before_finals_offers_its_next_round_and_keeps_advance_secondary(
    host_client, swiss_after_round_1
):
    stage = swiss_after_round_1
    finals = StageFactory(
        league=stage.league, name="Finals", order=stage.order + 1, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=stage)
    response = host_client.get(_league_url("league_detail", stage.league))
    body = response.content.decode()
    assert _steps(response) == {
        "Swiss": ("swiss_round", "Generate round 2 of 3"),
        "Finals": None,
    }
    # Advancing early stays possible, but only as a plain link under "More".
    assert "Advance to Finals now" in body
    # A stage after it means no early exit to a next stage.
    assert "Generate next stage now" not in body


def test_source_without_results_offers_no_advance_step_and_says_why(host_client, fixture_league):
    groups = StageFactory(league=fixture_league, name="Groups", order=1)
    for _ in range(4):
        StageEntryFactory(stage=groups)
    finals = StageFactory(
        league=fixture_league, name="Finals", order=2, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=groups)
    response = host_client.get(_league_url("league_detail", fixture_league))
    assert _steps(response) == {"Groups": None, "Finals": None}
    html = response.content.decode()
    assert 'data-advance-reason="source_no_results"' in html


def test_next_swiss_round_is_hidden_from_non_hosts(client_for, swiss_after_round_1):
    stage = swiss_after_round_1
    for role in ("referee", "viewer", "anon"):
        response = client_for(role).get(_league_url("league_detail", stage.league))
        body = response.content.decode()
        assert _steps(response) == {"Swiss": None}, role
        assert _next_round_link(stage) not in body, role
        assert "Generate next stage now" not in body, role


def test_stage_name_links_to_the_stage(client_for, public_tournament, stage):
    role, url_name = "host", "soccer:stage_progress"
    url = reverse(
        url_name,
        kwargs={"slug": public_tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    body = client_for(role).get(_league_url("league_detail", stage.league)).content.decode()
    assert f'<a href="{url}">{stage.name}</a>' in body


def test_featured_knockout_shows_the_ranking_not_a_points_table(host_client, fixture_league):
    stage = _stage_with_fixtures(fixture_league, STAGE_TYPE_SINGLE_ELIM, 2, se_bracket_size=2)
    report_match(stage.matches.get(), 2, 0)
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    assert "Final ranking" in body and "Full ranking" in body
    assert "Won the final" in body
    assert "Full standings" not in body


def test_featured_knockout_without_results_has_no_ranking_panel(host_client, fixture_league):
    _stage_with_fixtures(fixture_league, STAGE_TYPE_SINGLE_ELIM, 2, se_bracket_size=2)
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    assert "Full ranking" not in body and "Full standings" not in body


@pytest.mark.parametrize(
    ("knockout_format", "size", "teams", "pill"),
    [
        ("page_playoff", 3, 3, "Knockout · Page playoff"),
        ("final_third", 4, 4, "Knockout · Final and third place"),
        ("bracket", 4, 4, None),
    ],
)
def test_detail_type_pill_names_a_non_bracket_knockout(
    host_client, fixture_league, knockout_format, size, teams, pill
):
    _stage_with_fixtures(
        fixture_league,
        STAGE_TYPE_SINGLE_ELIM,
        teams,
        se_bracket_size=size,
        knockout_format=knockout_format,
        third_place_match=size == 4,
    )
    body = host_client.get(_league_url("league_detail", fixture_league)).content.decode()
    assert (pill in body) if pill else ("Knockout ·" not in body)


def _calendar_data(body):
    """The ``cal-data`` of the page's calendar component."""
    found = re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', body, re.S)
    return json.loads(found.group(1)) if found else None


def test_staff_league_page_shows_the_calendar_cut_to_that_league(host_client, tournament):
    ours = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    other = LeagueFactory(tournament=tournament, abbrev="OT", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    our_field = FieldFactory(tournament=tournament, name="Field 1")
    our_field.leagues.set([ours])
    other_field = FieldFactory(tournament=tournament, name="Field 2")
    other_field.leagues.set([other])
    room = FieldFactory(tournament=tournament, name="Room 1", group="room")
    FieldFactory(tournament=tournament, name="Room 2", group="room")
    mine = scheduled_match(StageFactory(league=ours), field=our_field, start=at(tournament, 9))
    scheduled_match(StageFactory(league=other), field=other_field, start=at(tournament, 9))
    our_team = TeamFactory(league=ours)
    other_team = TeamFactory(league=other)
    start = at(tournament, 12)

    def item(name, *, disciplines="", leagues=(), teams=(), rooms=()):
        event = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            disciplines=disciplines,
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
        )
        event.leagues.set(leagues)
        event.teams.set(teams)
        event.fields.set(rooms)

    item("Lunch")
    item("Soccer briefing", disciplines="soccer", rooms=[room])
    item("SO captains", leagues=[ours])
    item("SO photo", teams=[our_team])
    item("OT captains", leagues=[other])
    item("OT photo", teams=[other_team])
    item("Rescue briefing", disciplines="rescue", leagues=[rescue])

    body = host_client.get(_league_url("league_detail", ours)).content.decode()
    panel = body.split('id="league-calendar"')[1]
    assert f'data-league-page="{ours.pk}"' in panel
    data = _calendar_data(body)
    assert [lg["abbrev"] for lg in data["leagues"]] == ["SO"]
    assert [m["id"] for m in data["matches"]] == [mine.pk]
    assert {t["league"] for t in data["teams"]} == {ours.pk}
    assert our_team.pk in {t["id"] for t in data["teams"]}
    expected = ["Lunch", "SO captains", "SO photo", "Soccer briefing"]
    assert sorted(e["name"] for e in data["events"]) == expected
    # Its fields and the rooms its items use; not the other league's field nor an unused room.
    assert sorted(t["name"] for t in data["tables"]) == ["Field 1", "Room 1"]
    # A refresh (after a move, a publish) asks for the same cut.
    refreshed = host_client.get(data["urls"]["data"]).json()
    assert [m["id"] for m in refreshed["matches"]] == [mine.pk]
    assert sorted(e["name"] for e in refreshed["events"]) == expected
    assert refreshed["urls"]["data"] == data["urls"]["data"]


@pytest.mark.parametrize(
    ("role", "shown"),
    [("host", True), ("soccer.committee", True), ("rescue.committee", False), ("anon", False)],
)
def test_league_calendar_is_for_the_league_s_staff(client_for, public_tournament, role, shown):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", league_type="soccer")
    body = client_for(role).get(_league_url("league_detail", league)).content.decode()
    assert ('id="league-calendar"' in body) == shown
    # Below the committee the read-only Schedule panel stays the league's calendar.
    assert ('id="league-schedule"' in body) == (not shown)
