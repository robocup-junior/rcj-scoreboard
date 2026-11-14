"""R52 and R54: the hand-in deadline is asked for when documents are set up, and the deadline field
has shortcut buttons."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.tests.factories import TournamentFactory
from documents.deadlines import deadline_shortcuts
from documents.models import Document
from documents.tests.factories import item_kwargs, item_pk, seed_standard

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def tournament():
    return TournamentFactory(
        timezone="Europe/Berlin",
        start_date=datetime.date(2027, 3, 29),  # the clocks change on 28 March 2027
        end_date=datetime.date(2027, 3, 31),
    )


def _update(league, where=None, **fields):
    """Set ``fields`` on the league's configs (``where``: filter kwargs), one save per row."""
    for config in Document.objects.filter(league=league, **(where or {})):
        for name, value in fields.items():
            setattr(config, name, value)
        config.save()


# --- R54: shortcuts ------------------------------------------------------------------------


def test_both_shortcuts_give_2359_anywhere_on_earth(tournament):
    from documents.deadlines import AOE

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


def test_the_settings_page_shows_the_buttons(client, tournament, league, host):
    seed_standard(league)
    config_url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": "SOC", "pk": item_pk(league, "poster")},
    )
    html = client.get(config_url).content.decode()
    assert 'data-deadline-shortcut="first_day"' in html
    assert 'data-deadline-shortcut="two_weeks_before"' in html
    assert "id_default_deadline" in html


# --- R52: ask for the deadline -------------------------------------------------------------


def test_a_seeded_item_starts_with_the_given_deadline_or_none(league):
    from documents.tests.factories import seed_item

    deadline = datetime.datetime(2027, 3, 15, 0, 0, tzinfo=BERLIN)
    assert seed_item(league, "tdp", deadline=deadline)[0].default_deadline == deadline
    assert seed_item(league, "poster")[0].default_deadline is None


def test_the_zone_is_saved_shown_and_the_local_reading_is_left_to_the_browser(
    client, tournament, league, host, hub_url
):
    import json

    from documents.tests.factories import seed_item

    config, _ = seed_item(league, "tdp")
    url = reverse("documents:settings", kwargs=item_kwargs(league, config))
    page = client.get(url).content.decode()
    assert page.index("Anywhere on Earth") < page.index("Tournament zone")  # AoE first
    data = {
        "name": config.name,
        "deadline_zone": "aoe",
        "default_deadline": "2027-03-29T23:59",
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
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
    hub = client.get(hub_url).content.decode()
    assert "Mon 29 Mar 23:59 AoE" in hub and "data-deadline=" in hub
    data["deadline_zone"] = "Europe/Berlin"
    data["default_deadline"] = "2027-03-29T23:59"
    client.post(url, data)
    config.refresh_from_db()
    assert config.deadline_zone == ""
    assert config.default_deadline == datetime.datetime(2027, 3, 29, 21, 59, tzinfo=datetime.UTC)
    assert "Mon 29 Mar 23:59 Europe/Berlin" in client.get(hub_url).content.decode()


def test_any_zone_is_stored_and_shown_and_a_late_evening_utc_hand_in_is_on_time(
    client, tournament, league, host, hub_url
):
    import json

    from documents.tests.factories import seed_item

    config, _ = seed_item(league, "tdp")
    url = reverse("documents:settings", kwargs=item_kwargs(league, config))
    page = client.get(url).content.decode()
    assert (
        page.index("Anywhere on Earth")
        < page.index("Tournament zone")
        < page.index(">Africa/Abidjan<")
    )
    data = {
        "name": config.name,
        "deadline_zone": "Asia/Tokyo",
        "default_deadline": "2027-03-29T23:59",
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "7",
        "scoring_bonus_points": "0",
    }
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.deadline_zone == "Asia/Tokyo"
    assert config.default_deadline == datetime.datetime(2027, 3, 29, 14, 59, tzinfo=datetime.UTC)
    assert "Mon 29 Mar 23:59 Asia/Tokyo" in client.get(hub_url).content.decode()
    assert 'value="2027-03-29T23:59"' in client.get(url).content.decode()
    data["deadline_zone"] = "Not/AZone"
    assert client.post(url, data).status_code == 400  # refused


# --- ${deadline} of a hand-in message -------------------------------------------------------


def test_the_deadline_variable_is_the_earliest_effective_deadline_of_open_documents(tournament):
    from core.mail_views import _build_variables
    from core.tests.factories import LeagueFactory, TeamFactory
    from documents.deadlines import deadline_text
    from documents.models import Submission
    from documents.tests.factories import DocumentFactory

    league = LeagueFactory(tournament=tournament, league_type="soccer")
    team = TeamFactory(league=league)
    day = datetime.datetime(2027, 3, 30, 12, 0, tzinfo=datetime.UTC)
    early = DocumentFactory(
        league=league, name="Early", requirement="required", default_deadline=day
    )
    later = day + datetime.timedelta(days=5)
    DocumentFactory(
        league=league,
        name="Late",
        requirement="required",
        default_deadline=later,
        deadline_zone="aoe",
    )

    def deadline(texts=None):
        return _build_variables(team, tournament, texts=texts)["deadline"]

    assert deadline() == deadline_text(day, "", tournament)
    # The team's own extension counts: the extended document is now the later one.
    extended = later + datetime.timedelta(days=1)
    row = Submission.objects.create(team=team, document=early, deadline=extended)
    assert deadline() == deadline_text(later, "aoe", tournament)
    # A document the team handed in is no longer asked for.
    row.submitted_at = day
    row.save()
    assert deadline() == deadline_text(later, "aoe", tournament)
    # Only worked out when a text uses it.
    assert deadline(("Hi ${team_name}",)) == ""
    assert deadline(("due ${deadline}",)) == deadline_text(later, "aoe", tournament)
