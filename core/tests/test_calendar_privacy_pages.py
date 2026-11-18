"""Who runs a calendar item or a run is staff information (#553): seated people never reach a
team's portal, the public schedule or a team's feed, while the seated referee's own feed
carries the item. Read through the real pages, as a team contact and as the public see them."""

import datetime

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.ical import links
from core.models import Stage, TeamEvent
from core.publish_state import set_published
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from core.tests.test_ical_team_referee import contact_client, feed
from core.tests.test_item_people import _add, _volunteer
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db

STAFF = ("Ida", "Asker", "Rita", "Refson", "Jude", "Judgeson")


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def seated(host_client, tournament):
    """A published interview for everyone with an interviewer and a referee seated, and a
    rescue team's run with a judge."""
    tournament.is_public = True
    tournament.save()
    league = LeagueFactory(tournament=tournament, abbrev="SOC")
    team = TeamFactory(league=league, name="Wolves")
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    rita = RefereeFactory(
        tournament=tournament, first_name="Rita", last_name="Refson", user=UserFactory()
    )
    seats = [("interviewer", f"user:{ida.user_id}"), ("referee", f"referee:{rita.pk}")]
    assert _add(host_client, tournament, seats, key="interview").status_code == 302
    item = TeamEvent.objects.get()
    set_published([item], "publish")

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(
        league=rescue, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
    )
    rescuers = TeamFactory(league=rescue, name="Rescuers")
    run = RescueRunFactory(
        stage=stage,
        team=rescuers,
        start_time=datetime.datetime.combine(
            tournament.start_date, datetime.time(11), tzinfo=datetime.UTC
        ),
    )
    jude = UserFactory(first_name="Jude", last_name="Judgeson")
    RunPerson.objects.create(run=run, user=jude)
    return type(
        "S", (), {"t": tournament, "team": team, "rescuers": rescuers, "rita": rita, "run": run}
    )


def _clean(text):
    leaked = [name for name in STAFF if name in text]
    assert leaked == []


@pytest.mark.parametrize("which", ["team", "rescuers"])
def test_a_team_contact_sees_the_item_and_run_but_no_staff_name(seated, which):
    team = getattr(seated, which)
    client, _user = contact_client(team, email=f"{which}@example.test")
    base = {"slug": seated.t.slug, "team_pk": team.pk}
    schedule = client.get(reverse("portal:schedule", kwargs=base))
    assert schedule.status_code == 200
    text = schedule.content.decode()
    assert "Talk" in text
    assert ("Rescue run" in text) == (which == "rescuers")
    _clean(text)
    home = client.get(reverse("portal:home", kwargs=base))
    assert home.status_code == 200
    _clean(home.content.decode())


def test_the_public_schedule_and_calendar_show_no_staff_name(seated):
    public = Client()
    url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": seated.t.slug, "abbrev": "RL", "team_pk": seated.rescuers.pk},
    )
    page = public.get(url)
    assert page.status_code == 200
    assert "Rescue run" in page.content.decode()
    _clean(page.content.decode())
    for query in ("", "?by=people"):
        response = public.get(
            reverse("tournament:calendar", kwargs={"slug": seated.t.slug}) + query
        )
        _clean(response.content.decode())
        data = public.get(reverse("tournament:calendar_data", kwargs={"slug": seated.t.slug}))
        _clean(data.content.decode())


def test_team_feeds_carry_no_staff_name_and_the_seated_referee_feed_has_the_item(seated):
    for team in (seated.team, seated.rescuers):
        response, events = feed(links.get_or_create_link(seated.t, "team", team=team)[0])
        assert response.status_code == 200 and events
        _clean(response.content.decode())
    league_feed, runs = feed(
        links.get_or_create_link(seated.t, "league", league=seated.rescuers.league)[0]
    )
    _clean(league_feed.content.decode())
    assert [(str(e["SUMMARY"]), str(e["LOCATION"])) for e in runs] == [
        ("Rescue run: Rescuers (RL)", seated.run.field.name)
    ]
    _response, mine = feed(links.get_or_create_link(seated.t, "referee", referee=seated.rita)[0])
    assert [str(e["SUMMARY"]) for e in mine] == ["Talk"]
