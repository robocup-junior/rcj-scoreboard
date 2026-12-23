"""'Up next' / 'Next up' go only to matches still to start (PUB-070, ST-068): a match whose
start has passed is not upcoming, even while nobody has reported it yet."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _league_page(client, league):
    return client.get(
        reverse(
            "tournament:league_detail",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
        )
    )


@pytest.fixture
def matches(stage):
    """An unreported match that started an hour ago, one to come and one without a time."""
    now = timezone.now()
    league = stage.league
    return {
        "started": MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league, name="Started Home"),
            scheduled_start=now - datetime.timedelta(hours=1),
        ),
        "future": MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league, name="Future Home"),
            scheduled_start=now + datetime.timedelta(hours=1),
        ),
        "untimed": MatchFactory(stage=stage, scheduled_start=None),
    }


@pytest.mark.parametrize("role", ["anon", "host"])
def test_league_up_next_leaves_out_matches_whose_start_has_passed(
    client_for, public_tournament, stage, matches, role
):
    response = _league_page(client_for(role), stage.league)
    assert [m.pk for m in response.context["upcoming_matches"]] == [
        matches["future"].pk,
        matches["untimed"].pk,
    ]
    assert response.context["upcoming_total"] == 2
    body = response.content.decode()
    assert "2 to play" in body
    # Only the list: a host's page also embeds the calendar, whose team filter names every team.
    up_next = body.split('<ul class="upnext">', 1)[1].split("</ul>", 1)[0]
    assert "Future Home" in up_next
    assert "Started Home" not in up_next


@pytest.mark.sweep
def test_league_up_next_is_hidden_when_every_match_has_started(client, public_tournament, stage):
    MatchFactory(stage=stage, scheduled_start=timezone.now() - datetime.timedelta(minutes=5))
    response = _league_page(client, stage.league)
    assert list(response.context["upcoming_matches"]) == []
    assert "Up next" not in response.content.decode()


def test_team_page_next_up_is_the_next_future_match(client, public_tournament, stage):
    team = TeamFactory(league=stage.league, name="Ours")
    now = timezone.now()
    MatchFactory(
        stage=stage,
        home_team=team,
        away_team=TeamFactory(league=stage.league, name="Earlier Rival"),
        scheduled_start=now - datetime.timedelta(hours=1),
    )
    MatchFactory(
        stage=stage,
        home_team=team,
        away_team=TeamFactory(league=stage.league, name="Later Rival"),
        scheduled_start=now + datetime.timedelta(hours=1),
    )
    response = client.get(
        reverse(
            "tournament:team_schedule",
            kwargs={
                "slug": public_tournament.slug,
                "abbrev": stage.league.abbrev,
                "team_pk": team.pk,
            },
        )
    )
    upcoming = response.context["schedule"]["upcoming"]
    assert [row.title for row in upcoming] == ["Soccer vs Later Rival"]
    body = response.content.decode()
    next_up = body[body.index("team-public-next") :]
    next_up = next_up[: next_up.index("</div>")]
    assert "Later Rival" in next_up
    assert "Earlier Rival" not in next_up
