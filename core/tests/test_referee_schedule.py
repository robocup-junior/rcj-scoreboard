"""Referee schedules: the per-referee and "my matches" pages, and home."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
)
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


def at(month, day, hour=12, year=2027):
    return datetime.datetime(year, month, day, hour, tzinfo=datetime.UTC)


def match_in(tournament, scheduled_start, **fields):
    stage = StageFactory(league=LeagueFactory(tournament=tournament))
    return MatchFactory(stage=stage, scheduled_start=scheduled_start, **fields)


def assign(referee, scheduled_start, **fields):
    match = match_in(referee.tournament, scheduled_start, **fields)
    return MatchRefereeFactory(referee=referee, match=match)


def my_matches_url(tournament):
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


def test_the_referee_pages_are_for_linked_people_only(client_for, client, public_tournament):
    public = TournamentFactory(is_public=True)
    # (The sign-in redirect and the linked referee's 200 of referee_matches: the access matrix.)
    client.force_login(RefereeFactory(tournament=public, person__user=UserFactory()).person.user)
    private_ref = RefereeFactory(tournament=TournamentFactory(is_public=False))
    for slug, pk in ((private_ref.tournament.slug, private_ref.pk), (public.slug, private_ref.pk)):
        url = reverse("tournament:referee_matches", kwargs={"slug": slug, "pk": pk})
        assert client.get(url).status_code == 404

    # A private slug answers like a missing one: both send a signed-out caller to sign in.
    private = public_tournament
    private.is_public = False
    private.save()
    assert_access(client_for, my_matches_url(private), anon="login")
    missing = reverse("tournament:my_matches", kwargs={"slug": "does-not-exist"})
    client.logout()
    response = client.get(missing)
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={missing}"
    private.is_public = True
    private.save()
    assert_access(client_for, my_matches_url(private), anon="login", viewer=404)

    # The old url forwards, and the sidebar link is only for referees.
    user = UserFactory()
    RefereeFactory(tournament=public_tournament, person__user=user)
    client.force_login(user)
    response = client.get(f"/t/{public_tournament.slug}/my-matches/")
    assert response.status_code == 301
    assert response["Location"] == my_matches_url(public_tournament)
    assert my_matches_url(public_tournament).endswith("/my-schedule/")
    dashboard = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    assert b"My schedule" in client.get(dashboard).content
    client.force_login(UserFactory())
    assert b"My schedule" not in client.get(dashboard).content


def test_a_round_over_a_summer_time_change_names_both_zones():
    tz = ZoneInfo("Europe/Bratislava")
    start = datetime.datetime(2027, 3, 27, 9, tzinfo=tz)  # the clocks change on 28 March
    times = {"start": start, "end": start + datetime.timedelta(days=1), "match_count": 2}
    entry = {"league": {"abbrev": "SE"}, "rounds": [{"title": "Round 1", **times}]}
    page = render_to_string(
        "referee/_round_schedule.html", {"entry": entry, "tournament": {"timezone": tz.key}}
    )
    assert "Sat 27 Mar 09:00 CET &ndash; Sun 28 Mar 09:00 CEST" in page
