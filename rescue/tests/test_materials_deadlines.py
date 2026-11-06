"""R52 and R54: the hand-in deadline is asked for when materials are set up, the deadline field
has shortcut buttons, and a to-do stays open until the hand-in links were sent to the teams."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.scopes import StaffSnapshot
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from core.todo import TodoContext, league_todo
from rescue.documents import DocumentConfig
from rescue.materials import ensure_soccer_materials, mark_links_sent, parse_deadline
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


def test_shortcuts_are_computed_in_tournament_local_time(tournament):
    shortcuts = {s["key"]: s for s in deadline_shortcuts(tournament)}
    assert shortcuts["first_day"]["label"] == "First day of the tournament"
    assert shortcuts["first_day"]["value"] == "2027-03-29T00:00"
    assert shortcuts["two_weeks_before"]["label"] == "Two weeks before"
    assert shortcuts["two_weeks_before"]["value"] == "2027-03-15T00:00"
    # The values read back in the tournament zone, across the clock change, as local midnight.
    first, _ = parse_deadline(tournament, shortcuts["first_day"]["value"])
    assert first == datetime.datetime(2027, 3, 29, 0, 0, tzinfo=BERLIN)
    assert first.utcoffset() == datetime.timedelta(hours=2)
    before, _ = parse_deadline(tournament, shortcuts["two_weeks_before"]["value"])
    assert before.utcoffset() == datetime.timedelta(hours=1)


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


def test_todo_stays_open_until_the_links_are_marked_sent(client, tournament, league, host):
    ensure_soccer_materials(league)
    (item,) = _todo_item(league)
    assert item.title == "Send the hand-in links to teams"
    assert item.state == "open"
    assert item.required  # the tdp and poster are required
    assert item.url == _hub(tournament)

    response = client.post(_hub(tournament), {"action": "links_sent", "league": league.pk})
    assert response.status_code == 302
    (item,) = _todo_item(league)
    assert item.state == "done"
    assert (
        DocumentConfig.objects.filter(league=league, links_sent_at=None, requirement="off").count()
        == 0
    )


def test_a_material_added_later_reopens_the_todo(league):
    ensure_soccer_materials(league)
    mark_links_sent(league)
    assert _todo_item(league)[0].state == "done"
    _update(league, {"template_key": "video"}, links_sent_at=None)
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


def test_marking_sent_needs_the_materials_capability(client, tournament, league):
    ensure_soccer_materials(league)
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="scorekeeper")
    client.force_login(user)
    response = client.post(_hub(tournament), {"action": "links_sent", "league": league.pk})
    assert response.status_code in (403, 404)
    assert _todo_item(league)[0].state == "open"
