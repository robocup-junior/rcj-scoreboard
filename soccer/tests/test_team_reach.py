"""Staff-only "Reach team" (#384): who sees a team's Discord and phone, and no N+1."""

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import now

from core.models import TeamContact
from core.tests.factories import TeamFactory, UserFactory
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import MatchFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

PHONE = "+436601234567"
HANDLE = "wolfpack.mentor"


def match(tournament, league, stage):
    home = TeamFactory(league=league, name="Robo Wölfe")
    away = TeamFactory(league=league, name="Žilina Bots")
    TeamContact.objects.create(
        team=home,
        email="m@example.test",
        kind="mentor",
        name="Jürgen",
        phone=PHONE,
        discord_handle=HANDLE,
        consent_at=now(),
    )
    TeamContact.objects.create(
        team=away, email="z@example.test", phone="+421900123456", consent_at=now()
    )
    return MatchFactory(stage=stage, home_team=home, away_team=away, code="M1")


def _client(client, tournament, role):
    user = UserFactory()
    if role:
        give_permission(user, tournament, role)
    client.force_login(user)
    return client


def _pages(tournament, stage, match):
    kw = {"slug": tournament.slug}
    return {
        "progress": reverse(
            "soccer:stage_progress", kwargs={**kw, "abbrev": stage.league.abbrev, "pk": stage.pk}
        ),
        "edit": reverse("soccer:match_edit", kwargs={**kw, "number": match.number}),
        "desk": reverse("soccer:results_entry", kwargs=kw),
    }


def _committee_sees_reach_team(client, tournament, stage, match, role):
    _client(client, tournament, role)
    for name, url in _pages(tournament, stage, match).items():
        body = client.get(url).content.decode()
        assert "Reach team" in body, name
        assert PHONE in body and f"https://wa.me/{PHONE[1:]}" in body, name
        assert HANDLE in body, name
        assert "WhatsApp Robo Wölfe mentor" in body.replace("  ", " "), name


def _host_sees_reach_team(host_client, tournament, stage, match):
    for url in _pages(tournament, stage, match).values():
        assert PHONE in host_client.get(url).content.decode()


def _other_signed_in_users_do_not(client, tournament, stage, match, role):
    _client(client, tournament, role)
    for url in _pages(tournament, stage, match).values():
        response = client.get(url)
        assert PHONE not in response.content.decode()
        assert HANDLE not in response.content.decode()


def _anonymous_sees_nothing(tournament, stage, match):
    client = Client()  # the fixture client is signed in as the host
    for url in _pages(tournament, stage, match).values():
        assert PHONE not in client.get(url, follow=True).content.decode()


def _assigned_referee_does_not_see_it(client, tournament, stage, match):
    from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

    match.scheduled_start = now()
    match.save()
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    MatchRefereeFactory(match=match, referee=referee)
    client.force_login(user)
    response = client.get(_pages(tournament, stage, match)["edit"])
    assert PHONE not in response.content.decode()


def _team_schedule_never_shows_it(host_client, tournament, league, match):
    url = reverse(
        "tournament:team_schedule",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "team_pk": match.home_team_id},
    )
    body = host_client.get(url).content.decode()
    assert PHONE not in body and "Reach team" not in body


def _query_count_does_not_grow_with_matches(host_client, tournament, stage, match, page):
    url = _pages(tournament, stage, match)[page]
    host_client.get(url)
    with CaptureQueriesContext(connection) as few:
        host_client.get(url)
    for i in range(4):
        home = TeamFactory(league=stage.league, name=f"H{i}")
        away = TeamFactory(league=stage.league, name=f"A{i}")
        TeamContact.objects.create(
            team=home, email=f"h{i}@x.test", phone=f"+4366000000{i:02d}", consent_at=now()
        )
        MatchFactory(stage=stage, home_team=home, away_team=away, code=f"X{i}")
    with CaptureQueriesContext(connection) as many:
        body = host_client.get(url).content.decode()
    assert "+436600000003" in body  # the new rows were on the page
    assert len(many) == len(few)


def test_team_reach(client, tournament, stage, host_client, league, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            (_committee_sees_reach_team, {"role": "soccer.committee"}),
            _host_sees_reach_team,
            (_other_signed_in_users_do_not, {"role": "soccer.inspector"}),
            (_other_signed_in_users_do_not, {"role": None}),
            _anonymous_sees_nothing,
            _assigned_referee_does_not_see_it,
            _team_schedule_never_shows_it,
            (_query_count_does_not_grow_with_matches, {"page": "progress"}),
            (_query_count_does_not_grow_with_matches, {"page": "desk"}),
        ],
        client=client,
        tournament=tournament,
        stage=stage,
        host_client=host_client,
        host=host,
        league=league,
        lazy={"match": match},
    )
