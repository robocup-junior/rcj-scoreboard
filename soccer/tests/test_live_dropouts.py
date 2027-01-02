"""The to-do about a live score that dropped out."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TodoDismissal
from core.setup.todo import TodoContext, Urgency
from core.setup.todo_rules import Value, save_rule
from core.tests.factories import FieldFactory, TeamFactory
from soccer import todo
from soccer.models import LiveState
from soccer.services.live_dropouts import KIND, dropped_out
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.live_page import live

pytestmark = pytest.mark.django_db
SECOND = dt.timedelta(seconds=1)
CONTROLLER = {"source": LiveState.Source.CONTROLLER}


@pytest.fixture
def match(stage, tournament):
    return MatchFactory(stage=stage, field=FieldFactory(tournament=tournament, name="Field 2"))


def _dropped(match, now=None):
    return [s.match for s in dropped_out(match.stage.league.tournament, now or timezone.now())]


def test_hosts_and_the_soccer_committee_see_it_until_the_phone_is_back(
    client_for, tournament, match
):
    live(match, silent=90 * SECOND)
    title = f"No live score from match {match.code} any more"
    page = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    asked = reverse("soccer:live_dropouts", kwargs={"slug": tournament.slug})
    for role in ("host", "soccer.committee"):
        client = client_for(role)
        text = client.get(page).content.decode()
        score = f"{match.home_team} 2\N{EN DASH}1 {match.away_team} (first half)"
        assert title in text and "Field 2: the referee&#x27;s phone" in text and score in text
        assert len(client.get(asked).json()["dropouts"]) == 1
    others = client_for("rescue.committee")
    assert title not in others.get(page).content.decode()
    assert others.get(asked).status_code == 403

    live(match)
    assert title not in client.get(page).content.decode()
    assert client.get(asked).json() == {"dropouts": []}


def test_needs_you_names_it_before_older_to_dos(host_client, tournament, match):
    today = timezone.now().date()
    tournament.start_date, tournament.end_date = today - dt.timedelta(days=1), today
    tournament.save(update_fields=["start_date", "end_date"])
    live(match, silent=90 * SECOND)
    page = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    first, *others = [row.item for row in page.context["needs"]["rows"]]
    assert first.step == "live_dropout"
    assert any(item.due and item.due < first.due for item in others)


def test_it_is_among_the_most_urgent_and_each_drop_out_is_a_new_one(tournament, match, host):
    def item():
        ctx = TodoContext.load(tournament, staff=None, user=host)
        found = [i for i in todo.items(match.stage.league, ctx) if i.step == "live_dropout"]
        return found[0] if found else None

    live(match, silent=300 * SECOND)
    first = item()
    assert first.urgency(timezone.now()) == Urgency.OVERDUE
    TodoDismissal.objects.create(tournament=tournament, key=first.key, dismissed_by=host)
    assert item().dismissed
    live(match, silent=90 * SECOND)
    assert not item().dismissed


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("over", "silent", "counts"),
    [
        ({}, 50, False),  # a phone tries again at most 45 seconds after an outage
        ({"running": False}, 70, True),  # it sends while the clock stands, too
        ({"game_stage": "full_time"}, 70, False),
        ({"game_stage": "half_time", "remaining_ms": 300_000}, 330, False),  # locked in the break
        ({"game_stage": "half_time", "remaining_ms": 300_000}, 370, True),
        ({}, 13 * 3600, False),
        (CONTROLLER, 70, True),
        # It sends before the start and in the break too, where it may not know the time left.
        (CONTROLLER | {"game_stage": "pre"}, 70, False),
        (CONTROLLER | {"game_stage": "half_time", "remaining_ms": 300_000}, 70, True),
        (CONTROLLER | {"game_stage": "half_time", "remaining_ms": None}, 70, True),
    ],
)
def test_when_silence_counts(match, over, silent, counts):
    live(match, silent=silent * SECOND, **over)
    assert _dropped(match) == ([match] if counts else [])


@pytest.mark.sweep
def test_a_result_ends_it_and_other_teams_are_named(match, tournament, host):
    carol = TeamFactory(league=match.stage.league, name="Carol")
    live(match, silent=90 * SECOND, home_team_id=carol.pk, **CONTROLLER)
    ctx = TodoContext.load(tournament, staff=None, user=host)
    (item,) = [i for i in todo.items(match.stage.league, ctx) if i.step == "live_dropout"]
    assert "the controller has sent nothing" in item.hint
    assert f"Carol 2\N{EN DASH}1 {match.away_team}" in item.hint
    report_match(match, 1, 0)
    assert _dropped(match) == []


@pytest.mark.parametrize(
    ("value", "silent", "expected"),
    [
        (Value(True, 120), 119, False),
        (Value(True, 120), 121, True),
        (Value(False), 121, False),
    ],
)
def test_the_to_do_settings_say_when_it_appears(host, tournament, match, value, silent, expected):
    live(match, silent=silent * SECOND)
    save_rule(tournament, KIND.step, value, by=host)
    assert bool(_dropped(match)) is expected


def test_an_open_page_hears_of_other_teams_and_of_another_time(
    host_client, tournament, match, host
):
    live(match, silent=300 * SECOND)
    page = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    asked = reverse("soccer:live_dropouts", kwargs={"slug": tournament.slug})
    answers = [page.context["known_dropouts"], host_client.get(asked).json()["dropouts"]]
    assert answers[0] == answers[1]
    LiveState.objects.update(home_team=TeamFactory(league=match.stage.league))
    answers.append(host_client.get(asked).json()["dropouts"])
    save_rule(tournament, KIND.step, Value(True, 120), by=host)
    answers.append(host_client.get(asked).json()["dropouts"])
    assert answers[1] != answers[2] != answers[3]
