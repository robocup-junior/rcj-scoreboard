"""R52 and R54: the hand-in deadline is asked for when materials are set up, the deadline field
has shortcut buttons, and a to-do stays open until the hand-in links were sent to the teams."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.scopes import StaffSnapshot
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from core.todo import TodoContext, league_todo
from rescue.documents import DocumentConfig
from rescue.materials import ensure_soccer_materials, parse_deadline
from rescue.tests.factories import item_pk
from soccer.materials import deadline_shortcuts

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def tournament():
    return TournamentFactory(
        timezone="Europe/Berlin",
        start_date=datetime.date(2027, 3, 29),  # the clocks change on 28 March 2027
        end_date=datetime.date(2027, 3, 31),
    )


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _setup_url(league):
    return reverse(
        "materials:league_setup", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _hub(tournament):
    return reverse("materials:hub", kwargs={"slug": tournament.slug})


def _update(league, where=None, **fields):
    """Set ``fields`` on the league's configs (``where``: filter kwargs), one save per row."""
    for config in DocumentConfig.objects.filter(league=league, **(where or {})):
        for name, value in fields.items():
            setattr(config, name, value)
        config.save()


def _todo_item(league):
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
    )
    return [i for i in league_todo(league, ctx=ctx) if i.step == "handin_links"]


# --- R54: shortcuts ------------------------------------------------------------------------


def test_both_shortcuts_give_2359_anywhere_on_earth(tournament):
    from rescue.deadlines import AOE

    shortcuts = {s["key"]: s for s in deadline_shortcuts(tournament)}
    assert shortcuts["first_day"]["label"] == "First day of the tournament"
    assert shortcuts["first_day"]["value"] == "2027-03-29T23:59"
    assert shortcuts["two_weeks_before"]["label"] == "Two weeks before"
    assert shortcuts["two_weeks_before"]["value"] == "2027-03-15T23:59"
    assert {s["zone"] for s in shortcuts.values()} == {"aoe"}
    raw = datetime.datetime.strptime(shortcuts["first_day"]["value"], "%Y-%m-%dT%H:%M")
    deadline = raw.replace(tzinfo=AOE)
    assert deadline == datetime.datetime(2027, 3, 30, 11, 59, tzinfo=datetime.UTC)
    # A hand-in at 23:00 UTC on the day itself is not late.
    assert datetime.datetime(2027, 3, 29, 23, 0, tzinfo=datetime.UTC) < deadline


def test_parse_deadline_blank_and_garbage(tournament):
    assert parse_deadline(tournament, "") == (None, True)
    assert parse_deadline(tournament, "soon") == (None, False)


def test_the_settings_page_shows_the_buttons(client, tournament, league, host):
    ensure_soccer_materials(league)
    config_url = reverse(
        "materials:config",
        kwargs={"slug": tournament.slug, "abbrev": "SOC", "pk": item_pk(league, "poster")},
    )
    html = client.get(config_url).content.decode()
    assert 'data-deadline-shortcut="first_day"' in html
    assert 'data-deadline-shortcut="two_weeks_before"' in html
    assert "id_default_deadline" in html


# --- R52: ask for the deadline -------------------------------------------------------------


def test_a_seeded_item_starts_with_the_given_deadline_or_none(league):
    from rescue.materials import seed_item

    deadline = datetime.datetime(2027, 3, 15, 0, 0, tzinfo=BERLIN)
    assert seed_item(league, "tdp", deadline=deadline)[0].default_deadline == deadline
    assert seed_item(league, "poster")[0].default_deadline is None


# --- R52: the to-do -----------------------------------------------------------------------


def test_no_todo_before_materials_exist(league):
    assert _todo_item(league) == []


def _link_mail(team, status="sent"):
    from core.mail_models import OutboundEmail

    return OutboundEmail.objects.create(
        tournament=team.league.tournament,
        team=team,
        team_name=team.name,
        sport="soccer",
        to_email="a@example.test",
        subject="Links",
        kind=OutboundEmail.Kind.HANDIN_LINK,
        status=status,
        tracking_token=f"t{team.pk}{status}",
    )


def test_todo_stays_open_until_every_team_was_sent_its_link(client, tournament, league, host):
    from core.tests.factories import TeamFactory

    ensure_soccer_materials(league)
    first, second = TeamFactory(league=league), TeamFactory(league=league)
    (item,) = _todo_item(league)
    assert item.title == "Send the document links to teams"
    assert item.state == "open"
    assert item.required  # the tdp and poster are required
    assert item.url == _hub(tournament)
    _link_mail(first)
    _link_mail(second, status="error")  # a failed send is not a sent link
    assert _todo_item(league)[0].state == "open"
    _link_mail(second)
    assert _todo_item(league)[0].state == "done"


def test_a_team_added_later_reopens_the_todo(league):
    from core.tests.factories import TeamFactory

    ensure_soccer_materials(league)
    _link_mail(TeamFactory(league=league))
    assert _todo_item(league)[0].state == "done"
    TeamFactory(league=league)
    assert _todo_item(league)[0].state == "open"


def test_a_league_with_only_off_materials_has_no_todo(league):
    ensure_soccer_materials(league)
    _update(league, requirement="off", enabled=False)
    assert _todo_item(league) == []


def test_the_todo_is_due_at_the_earliest_deadline(league, tournament):
    ensure_soccer_materials(league)
    early = datetime.datetime(2027, 3, 1, tzinfo=BERLIN)
    _update(league, {"template_key": "poster"}, default_deadline=early)
    _update(
        league,
        {"template_key": "tdp"},
        default_deadline=datetime.datetime(2027, 3, 20, tzinfo=BERLIN),
    )
    assert _todo_item(league)[0].due == early


def test_the_zone_is_saved_shown_and_the_local_reading_is_left_to_the_browser(
    client, tournament, league, host
):
    import json

    from rescue.materials import ensure_material
    from rescue.tests.test_materials_description import _item_kwargs

    config, _ = ensure_material(league, "tdp")
    url = reverse("materials:config", kwargs=_item_kwargs(league, config))
    page = client.get(url).content.decode()
    assert page.index("Anywhere on Earth") < page.index("Tournament zone")  # AoE first
    data = {
        "deadline_zone": "aoe",
        "default_deadline": "2027-03-29T23:59",
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "7",
        "scoring_bonus_points": "0",
    }
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.deadline_zone == "aoe"
    assert config.default_deadline == datetime.datetime(2027, 3, 30, 11, 59, tzinfo=datetime.UTC)
    reread = client.get(url).content.decode()
    assert 'value="2027-03-29T23:59"' in reread
    hub = client.get(_hub(tournament)).content.decode()
    assert "Mon 29 Mar 23:59 AoE" in hub and "data-deadline=" in hub
    data["deadline_zone"] = "Europe/Berlin"
    data["default_deadline"] = "2027-03-29T23:59"
    client.post(url, data)
    config.refresh_from_db()
    assert config.deadline_zone == ""
    assert config.default_deadline == datetime.datetime(2027, 3, 29, 21, 59, tzinfo=datetime.UTC)
    assert "Mon 29 Mar 23:59 Europe/Berlin" in client.get(_hub(tournament)).content.decode()


def test_any_zone_is_stored_and_shown_and_a_late_evening_utc_hand_in_is_on_time(
    client, tournament, league, host
):
    import json

    from rescue.materials import ensure_material
    from rescue.tests.test_materials_description import _item_kwargs

    config, _ = ensure_material(league, "tdp")
    url = reverse("materials:config", kwargs=_item_kwargs(league, config))
    page = client.get(url).content.decode()
    assert (
        page.index("Anywhere on Earth")
        < page.index("Tournament zone")
        < page.index(">Africa/Abidjan<")
    )
    data = {
        "deadline_zone": "Asia/Tokyo",
        "default_deadline": "2027-03-29T23:59",
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "7",
        "scoring_bonus_points": "0",
    }
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.deadline_zone == "Asia/Tokyo"
    assert config.default_deadline == datetime.datetime(2027, 3, 29, 14, 59, tzinfo=datetime.UTC)
    assert "Mon 29 Mar 23:59 Asia/Tokyo" in client.get(_hub(tournament)).content.decode()
    assert 'value="2027-03-29T23:59"' in client.get(url).content.decode()
    data["deadline_zone"] = "Not/AZone"
    assert client.post(url, data).status_code == 400  # refused
