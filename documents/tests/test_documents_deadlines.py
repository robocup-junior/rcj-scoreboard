"""R52 and R54: the hand-in deadline is asked for when documents are set up, and the deadline field
has shortcut buttons."""

import datetime
import json
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.deadlines import deadline_shortcuts
from documents.models import Document
from documents.tests.factories import item_kwargs, item_pk, seed_item, seed_standard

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


def _deadline_post(config, zone, local="2027-03-29T23:59"):
    return {
        "name": config.name,
        "deadline_zone": zone,
        "default_deadline": local,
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


@pytest.mark.parametrize(
    "zone,stored,utc,shown",
    [
        ("aoe", "aoe", (3, 30, 11, 59), "Mon 29 Mar 23:59 AoE"),
        ("Europe/Berlin", "", (3, 29, 21, 59), "Mon 29 Mar 23:59 Europe/Berlin"),
        ("Asia/Tokyo", "Asia/Tokyo", (3, 29, 14, 59), "Mon 29 Mar 23:59 Asia/Tokyo"),
    ],
)
def test_a_zone_is_stored_read_back_and_shown_on_the_hub(
    client, tournament, league, host, hub_url, zone, stored, utc, shown
):
    """The tournament's own zone is stored as blank; the local reading is left to the browser."""
    config, _ = seed_item(league, "tdp")
    url = reverse("documents:settings", kwargs=item_kwargs(league, config))

    assert client.post(url, _deadline_post(config, zone)).status_code == 302

    config.refresh_from_db()
    assert config.deadline_zone == stored
    assert config.default_deadline == datetime.datetime(2027, *utc, tzinfo=datetime.UTC)
    assert 'value="2027-03-29T23:59"' in client.get(url).content.decode()
    hub = client.get(hub_url).content.decode()
    assert shown in hub and "data-deadline=" in hub


def test_the_zone_picker_lists_anywhere_on_earth_first_and_refuses_an_unknown_zone(
    client, tournament, league, host
):
    config, _ = seed_item(league, "tdp")
    url = reverse("documents:settings", kwargs=item_kwargs(league, config))
    page = client.get(url).content.decode()
    assert (
        page.index("Anywhere on Earth")
        < page.index("Tournament zone")
        < page.index(">Africa/Abidjan<")
    )
    assert client.post(url, _deadline_post(config, "Not/AZone")).status_code == 400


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


def test_team_deadline_text_is_the_earliest_open_deadline_with_extensions(tournament):
    from django.utils import timezone

    from core.tests.factories import TeamFactory
    from documents.deadlines import deadline_text, team_deadline_text, team_deadline_texts
    from documents.models import Submission

    league = LeagueFactory(tournament=tournament, league_type="soccer")
    seed_standard(league)
    configs = list(Document.objects.filter(league=league).on())
    assert len(configs) >= 2
    first, second = configs[0], configs[1]
    soon = timezone.now() + datetime.timedelta(days=2)
    later = timezone.now() + datetime.timedelta(days=9)
    for config in configs:
        config.default_deadline = later
        config.save()
    first.default_deadline = soon
    first.save()
    alpha, bravo, charlie = (TeamFactory(league=league, name=n) for n in ("A", "B", "C"))
    # Alpha handed the earliest one in: its deadline no longer counts.
    done = Submission.objects.create(team=alpha, document=first, submitted_at=timezone.now())
    done.record_version()
    # Bravo has an extension on the second document, earlier than the league's.
    extension = timezone.now() + datetime.timedelta(days=1)
    Submission.objects.create(team=bravo, document=second, deadline=extension)

    texts = team_deadline_texts([alpha, bravo, charlie], tournament)

    zone = lambda config: config.deadline_zone  # noqa: E731
    assert texts[alpha.pk] == deadline_text(later, zone(second), tournament)
    assert texts[bravo.pk] == deadline_text(extension, zone(second), tournament)
    assert texts[charlie.pk] == deadline_text(soon, zone(first), tournament)
    assert team_deadline_text(charlie, tournament) == texts[charlie.pk]


def test_team_deadline_texts_cost_the_same_for_more_teams(tournament):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.tests.factories import TeamFactory
    from documents.deadlines import team_deadline_texts

    league = LeagueFactory(tournament=tournament, league_type="soccer")
    seed_standard(league)
    teams = [TeamFactory(league=league, name=f"T{i}") for i in range(6)]
    with CaptureQueriesContext(connection) as one:
        team_deadline_texts(teams[:1], tournament)
    with CaptureQueriesContext(connection) as many:
        team_deadline_texts(teams, tournament)
    assert len(many) == len(one)
