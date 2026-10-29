"""The setup wizard (#310 W2): shell, overview and the leagues step."""

import datetime

import pytest
from django.urls import reverse

from core import setup_templates
from core.models import League
from core.setup_apply import apply_template
from core.tests.factories import LeagueFactory
from soccer.models import LeagueScheduleOverrides
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, tournament):
    return reverse(
        f"tournament:setup_{name}" if name else "tournament:setup", kwargs={"slug": tournament.slug}
    )


@pytest.fixture
def templated(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    return tournament


def test_access(client_for, tournament):
    for name in ("", "leagues"):
        url = _url(name, tournament)
        assert_access(client_for, url, anon=404, viewer=403, scorer=403, host=200, region_admin=200)
    assert_access(
        client_for, _url("leagues", tournament), method="post", anon=404, viewer=403, scorer=403
    )


def test_overview_points_at_the_first_open_step(host_client, templated):
    response = host_client.get(_url("", templated))
    assert response.context["resume"]["step"].key == "leagues"
    assert b"RoboCupJunior standard" in response.content
    LeagueFactory(tournament=templated)
    assert host_client.get(_url("", templated)).context["resume"] is None


def test_the_leagues_step_preticks_the_templates_selectable_leagues(host_client, templated):
    form = host_client.get(_url("leagues", templated)).context["form"]
    assert form.initial["leagues"] == [
        "soccer_entry_infrared",
        "soccer_entry_standard_kit",
        "soccer_infrared",
        "soccer_vision",
    ]
    assert form.initial["slot_minutes"] == 40


def test_without_a_template_nothing_is_preticked(host_client, tournament):
    form = host_client.get(_url("leagues", tournament)).context["form"]
    assert form.initial["leagues"] == []


def _post(client, tournament, leagues, **extra):
    data = {"leagues": leagues, "slot_minutes": 40, "grid_start": "", **extra}
    return client.post(_url("leagues", tournament), data)


def test_saving_creates_the_leagues_with_their_profiles_and_sets_the_defaults(
    host_client, templated
):
    response = _post(
        host_client,
        templated,
        ["soccer_infrared", "soccer_entry_standard_kit"],
        slot_minutes=45,
        grid_start="10:00",
    )
    assert response.status_code == 302
    assert response["Location"] == _url("", templated)
    infrared = templated.leagues.get(catalog_key="soccer_infrared")
    assert (infrared.abbrev, infrared.table_type, infrared.inspection_profile.category) == (
        "SIR",
        "2v2",
        "infrared",
    )
    assert templated.leagues.get(catalog_key="soccer_entry_standard_kit").table_type == "1v1"
    schedule = templated.schedule_template
    schedule.refresh_from_db()
    assert schedule.default_match_duration == datetime.timedelta(minutes=45)
    assert schedule.grid_anchor == datetime.time(10)


def test_saving_twice_makes_no_duplicates(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    response = _post(host_client, templated, ["soccer_vision"])
    assert response.status_code == 302
    assert templated.leagues.count() == 1


def test_unticking_an_unused_league_asks_first_and_removes_it_on_confirm(host_client, templated):
    _post(host_client, templated, ["soccer_vision", "soccer_infrared"])
    response = _post(host_client, templated, ["soccer_infrared"])
    assert response.status_code == 200  # the confirmation page, nothing deleted yet
    assert [lg.abbrev for lg in response.context["confirm_removal"]] == ["SV"]
    assert b"Remove and save" in response.content
    assert templated.leagues.count() == 2
    confirmed = _post(host_client, templated, ["soccer_infrared"], confirm_remove="1")
    assert confirmed.status_code == 302
    assert list(templated.leagues.values_list("abbrev", flat=True)) == ["SIR"]


def test_a_league_with_data_is_locked_and_links_to_its_delete_page(host_client, templated):
    from core.tests.factories import TeamFactory

    _post(host_client, templated, ["soccer_vision", "soccer_infrared"])
    sv = templated.leagues.get(abbrev="SV")
    TeamFactory.create_batch(2, league=sv)
    page = host_client.get(_url("leagues", templated))
    row = next(r for r in page.context["form"].rows if r["entry"].abbrev == "SV")
    assert row["locked"] == "In use: 2 teams." and row["checked"]
    delete = reverse("tournament:league_delete", kwargs={"slug": templated.slug, "abbrev": "SV"})
    assert delete.encode() in page.content
    # A disabled box is never posted; the league survives its absence, with no confirmation.
    response = _post(host_client, templated, ["soccer_infrared"])
    assert response.status_code == 302
    assert templated.leagues.filter(abbrev="SV").exists()


def test_a_league_used_since_the_page_loaded_is_kept_on_confirm(host_client, templated):
    from core.tests.factories import TeamFactory

    _post(host_client, templated, ["soccer_vision"])
    TeamFactory(league=templated.leagues.get())  # added in another tab after the page loaded
    # A stale form: the box looks unticked, the league has meanwhile become locked, so it stays.
    response = _post(host_client, templated, [], confirm_remove="1")
    assert response.status_code == 302
    assert templated.leagues.filter(abbrev="SV").exists()


def test_unticking_nothing_never_asks(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    assert _post(host_client, templated, ["soccer_vision"]).status_code == 302


def test_removing_only_the_unticked_and_adding_in_one_save(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    _post(host_client, templated, ["soccer_infrared"], confirm_remove="1")
    assert list(templated.leagues.values_list("abbrev", flat=True)) == ["SIR"]


def test_a_taken_code_is_refused_and_creates_nothing(host_client, templated):
    LeagueFactory(tournament=templated, abbrev="SIR", name="Mine")
    response = _post(host_client, templated, ["soccer_infrared", "soccer_vision"])
    assert response.status_code == 400
    assert "SIR" in str(response.context["form"].errors["leagues"])
    assert templated.leagues.count() == 1


def test_a_leagues_own_values_survive_unless_its_box_is_ticked(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    league = templated.leagues.get()
    LeagueScheduleOverrides.objects.create(
        league=league, match_duration=datetime.timedelta(minutes=30), grid_anchor=datetime.time(11)
    )
    page = host_client.get(_url("leagues", templated))
    assert "SV: slot 30 min, grid start 11:00" in [
        c[1] for c in page.context["form"].fields["use_shared"].choices
    ]
    _post(host_client, templated, ["soccer_vision"], slot_minutes=50)
    assert LeagueScheduleOverrides.objects.filter(league=league).exists()
    _post(host_client, templated, ["soccer_vision"], slot_minutes=50, use_shared=[str(league.pk)])
    assert not LeagueScheduleOverrides.objects.filter(league=league).exists()


@pytest.mark.parametrize(
    "bad", [{"slot_minutes": 0}, {"slot_minutes": "x"}, {"grid_start": "25:00"}]
)
def test_bad_values_re_render_without_saving(host_client, templated, bad):
    response = _post(host_client, templated, ["soccer_vision"], **bad)
    assert response.status_code == 400
    assert not templated.leagues.exists()


def test_an_archived_tournament_refuses_the_save(host_client, templated):
    templated.is_archived = True
    templated.save()
    assert _post(host_client, templated, ["soccer_vision"]).status_code == 423
    assert not League.objects.filter(tournament=templated).exists()
    assert host_client.get(_url("", templated)).status_code == 200


def test_creating_from_a_template_lands_in_the_wizard(client, region_admin, tournament):
    client.force_login(region_admin)
    payload = {
        "name": "Wizard Cup",
        "slug": "wizard-cup",
        "region": tournament.region,
        "start_date": "2026-06-01",
        "end_date": "2026-06-03",
        "timezone": "Europe/Bratislava",
        "description": "",
        "start_from": "rcj-standard",
    }
    response = client.post(reverse("core:tournament_create"), payload)
    assert response["Location"] == "/t/wizard-cup/setup/leagues/"
    # Nothing: today's behaviour, the dashboard.
    payload.update(slug="plain-cup", start_from="")
    assert client.post(reverse("core:tournament_create"), payload)["Location"] == "/t/plain-cup/"
