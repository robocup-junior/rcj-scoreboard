"""The Ctrl K overlay's data: what each role finds (matches, runs, teams, people, check-in) and
which recent places it is shown (``core.web.jump_search``)."""

import datetime
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, TeamContact, TeamEvent, TournamentMembership
from core.models.hours import tournament_tz
from core.people.models import Person
from core.people.onsite import copy_site_points
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _judge_url, _run_stage
from soccer.tests.factories import MatchFactory


def search(client, tournament, q):
    url = reverse("tournament:jump_search", kwargs={"slug": tournament.slug})
    response = client.post(url, json.dumps({"q": q}), content_type="application/json")
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    return response.json()["results"]


def state(client, tournament=None):
    query = {"t": tournament.slug} if tournament else {}
    return client.get(reverse("core:jump"), query).json()


def record(client, **entry):
    client.post(reverse("core:jump"), json.dumps(entry), content_type="application/json")


def kinds(results):
    return {item["kind"] for item in results}


@pytest.fixture
def people(tournament, league):
    """A volunteer, a team contact and a team, all called Zara, and another tournament's."""
    team = TeamFactory(league=league, name="Zara Robots")
    PersonFactory(tournament=tournament, first_name="Zara", last_name="Volunteer", email="")
    TeamContact.objects.create(team=team, name="Zara Member", email="zara@example.test")
    other = TournamentFactory(is_public=False)
    foreign = TeamFactory(league=LeagueFactory(tournament=other), name="Zara Foreign")
    PersonFactory(tournament=other, first_name="Zara", last_name="Elsewhere", email="")
    TeamContact.objects.create(team=foreign, name="Zara Stranger", email="s@example.test")
    return team


@pytest.mark.parametrize(
    ("role", "found"),
    [
        ("host", {"Zara Volunteer", "Zara Member"}),
        ("soccer.committee", {"Zara Volunteer", "Zara Member"}),
        ("soccer.inspector", set()),
        ("viewer", set()),
    ],
)
def test_people_are_found_only_by_who_may_open_their_page(
    client_for, public_tournament, people, role, found
):
    results = search(client_for(role), public_tournament, "zara")

    assert {item["label"] for item in results if item["kind"] == "person"} == found
    # The team schedule is a public page, so the team itself is found; no other tournament's.
    assert [item["label"] for item in results if item["kind"] == "team"] == ["Zara Robots"]


def test_a_private_tournament_answers_nothing_to_a_stranger(client_for, tournament, people):
    url = reverse("tournament:jump_search", kwargs={"slug": tournament.slug})
    body = json.dumps({"q": "zara"})

    response = client_for("viewer").post(url, body, content_type="application/json")

    assert response.status_code == 404


def test_a_team_shows_what_is_on_now_and_next_on_its_calendar(client_for, tournament):
    stage = _run_stage(tournament, status=Stage.Status.OPEN)
    team = TeamFactory(league=stage.league, name="Comets")
    RescueRunFactory(
        stage=stage, team=team, start_time=timezone.now() + datetime.timedelta(hours=2)
    )

    now = timezone.now()
    # A run in progress inside the event that began before it: the run is what is on now.
    RescueRunFactory(stage=stage, team=team, start_time=now - datetime.timedelta(minutes=1))
    TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        starts_at=now - datetime.timedelta(minutes=10),
        ends_at=now + datetime.timedelta(minutes=20),
        public=True,
        published_at=now,
    )

    (item,) = [i for i in search(client_for("host"), tournament, "comet") if i["kind"] == "team"]

    assert [line.split(" · ")[0] for line in item["lines"]] == ["Now", "Next"]
    assert "Briefing" not in item["lines"][0]


def test_the_exact_number_comes_first_and_only_for_who_enters_results(
    client_for, tournament, stage
):
    matches = [MatchFactory(stage=stage) for _ in range(11)]
    one = min(matches, key=lambda m: m.number)

    found = search(client_for("host"), tournament, str(one.number))

    assert [item["exact"] for item in found][:2] == [True, False]
    assert found[0]["pk"] == one.pk
    assert search(client_for("soccer.inspector"), tournament, str(one.number)) == []


@pytest.mark.parametrize("field", ["number", "code"])
def test_a_judge_finds_only_their_own_runs(client_for, tournament, stage, field):
    rescue = _run_stage(tournament)
    seated, other = RescueRunFactory.create_batch(2, stage=rescue)
    client = client_for("rescue.judge")
    judge = tournament.people.get().user
    RunPerson.objects.create(run=seated, user=judge)
    match = MatchFactory(stage=stage)

    def urls(ref):
        return [item["url"] for item in search(client, tournament, str(ref).lower())]

    assert _judge_url(rescue, seated) in urls(getattr(seated, field))
    assert _judge_url(rescue, other) not in urls(getattr(other, field))
    assert "match" not in kinds(search(client, tournament, str(match.number)))


@pytest.mark.parametrize("role", ["host", "soccer.committee"])
def test_check_in_is_offered_only_to_who_may_check_in_today(client_for, tournament, role):
    today = timezone.localdate(timezone=tournament_tz(tournament))
    tournament.start_date = tournament.end_date = today
    tournament.checkin_enabled = True
    tournament.save()
    copy_site_points(tournament)
    person = PersonFactory(
        tournament=tournament,
        first_name="Quinn",
        email="",
        status=Person.Status.APPROVED,
    )
    client = client_for(role)

    def checkins():
        (item,) = search(client, tournament, "quinn")
        return [link for link in item["links"] if "post" in link]

    offered = checkins()
    assert bool(offered) == (role == "host")
    if offered:
        # The offered post is the existing desk's, and checking in removes the offer.
        first = offered[0]
        client.post(first["post"], first["fields"])
        assert person.checkins.count() == 1
        assert first not in checkins()
        tournament.start_date = tournament.end_date = today + datetime.timedelta(days=1)
        tournament.save()
        assert checkins() == []
    else:
        # The desk itself refuses them, not only the overlay.
        url = reverse("tournament:onsite", kwargs={"slug": tournament.slug})
        fields = {
            "action": "checkin",
            "person": person.pk,
            "point": tournament.checkin_points.first().pk,
            "day": today.isoformat(),
        }
        assert client.post(url, fields).status_code == 403
        assert not person.checkins.exists()


def test_recent_places_are_the_accounts_and_follow_todays_access(client, user, tournament, league):
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    settings = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    person = PersonFactory(tournament=tournament)
    team = TeamFactory(league=league)
    record(client, kind="page", url=settings, label="Settings")
    record(client, kind="team", pk=team.pk, label="stale name", url=f"/t/{tournament.slug}/")
    # People are never kept, neither as their own kind nor as a page.
    person_url = reverse(
        "tournament:person_edit", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    record(client, kind="person", url=person_url, label=person.full_name)
    record(client, kind="page", url=person_url, label=person.full_name)

    assert [item["label"] for item in state(client, tournament)["recent"]] == [
        team.name,
        "Settings",
    ]

    TournamentMembership.objects.filter(user=user).delete()
    assert state(client)["recent"] == []


@pytest.mark.parametrize(("role", "kept"), [("host", True), ("soccer.committee", False)])
def test_a_page_is_offered_only_when_the_sidebar_shows_it(
    client_for, tournament, league, role, kept
):
    client = client_for(role)
    settings = reverse("tournament:edit", kwargs={"slug": tournament.slug})

    record(client, kind="page", url=settings, label="Settings")

    assert [item["url"] for item in state(client)["recent"]] == ([settings] if kept else [])


def test_a_saved_list_without_a_sidebar_link_is_offered(client_for, tournament, league):
    client = client_for("host")
    status = reverse("documents:submissions", kwargs={"slug": tournament.slug})
    StageFactory(league=league)
    client.get(status, {"sport": "soccer", "league": league.pk})

    assert [item["url"] for item in state(client, tournament)["saved"]] == [
        f"{status}?sport=soccer"
    ]


def test_outside_a_tournament_the_visible_tournaments_are_listed(client_for, tournament):
    TournamentFactory(is_public=False, name="Hidden")

    listed = state(client_for("host"))["tournaments"]

    assert [item["label"] for item in listed] == [tournament.name]


def test_a_person_shows_only_what_their_page_shows_and_a_shared_address_keeps_two_apart(
    client_for, tournament, league
):
    PersonFactory(
        tournament=tournament,
        first_name="Eva",
        last_name="Novak",
        email="e@x.test",
        staff_roles=["rescue.judge", "soccer.inspector"],
    )
    team = TeamFactory(league=league)
    TeamContact.objects.create(team=team, name="Jan Novak", email="e@x.test")

    found = {i["label"]: i for i in search(client_for("soccer.committee"), tournament, "novak")}

    assert set(found) == {"Eva Novak", "Jan Novak"}
    assert "Rescue" not in found["Eva Novak"]["where"]
