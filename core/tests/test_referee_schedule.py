"""Referee schedules: the per-referee and "my matches" pages, and home."""

import datetime

import pytest
from django.urls import reverse

from core.models import StageRound
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
)
from tests.audit_guard import unlogged_writes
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


def test_my_matches_lists_the_assignments_of_the_logged_in_referee(client, public_tournament):
    user = UserFactory()
    ref = RefereeFactory(tournament=public_tournament, person__user=user)
    later = assign(ref, at(1, 2)).match
    sooner = assign(ref, at(1, 1)).match
    # MatchReferee.clean() rejects unscheduled or finished matches, so bypass it.
    unscheduled = match_in(ref.tournament, None)
    with unlogged_writes("test data: an assignment clean() would refuse"):
        MatchReferee.objects.bulk_create([MatchReferee(match=unscheduled, referee=ref)])
    done = assign(ref, at(1, 1, year=2025)).match
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=done.pk).update(status=Match.Status.COMPLETED)
    client.force_login(user)
    response = client.get(my_matches_url(public_tournament))
    assert response.status_code == 200 and b"My schedule" in response.content
    assert ref.person.last_name.encode() in response.content
    page = response.content.decode()

    def row(match):
        return page.index(f">{match.code}</span>")

    assert page.index(">Upcoming</h3>") < row(sooner) < row(later)  # soonest first
    assert row(later) < page.index(">Unscheduled</h3>") < row(unscheduled)
    assert row(unscheduled) < page.index("Past matches (1)") < row(done)

    # No assignment yet.
    nobody = UserFactory()
    RefereeFactory(tournament=public_tournament, person__user=nobody)
    client.force_login(nobody)
    page = client.get(my_matches_url(public_tournament)).content.decode()
    assert "No matches are assigned to you yet" in page
    # W-20: nothing upcoming because the matches are played, not because none are assigned.
    played = UserFactory()
    played_ref = RefereeFactory(tournament=public_tournament, person__user=played)
    finished = assign(played_ref, at(1, 1, year=2025))
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=finished.match_id).update(status=Match.Status.COMPLETED)
    client.force_login(played)
    page = client.get(my_matches_url(public_tournament)).content.decode()
    assert "all 1 match assigned to you is played" in page
    assert "No matches are assigned to you yet" not in page

    # D-W-20: besides the referee's own matches, each round's time span of the league.
    viewer = UserFactory()
    mine_ref = RefereeFactory(tournament=public_tournament, person__user=viewer)
    stage = StageFactory(
        league=LeagueFactory(tournament=public_tournament),
        stage_type=STAGE_TYPE_SWISS,
        name="Swiss",
    )
    SoccerStageConfigFactory(stage=stage, swiss_rounds=2)
    round1, round2 = (StageRound.objects.create(stage=stage, index=i) for i in (1, 2))
    ten = datetime.timedelta(minutes=10)
    mine = MatchFactory(stage=stage, stage_round=round1, scheduled_start=at(3, 1, 9), duration=ten)
    MatchFactory(stage=stage, stage_round=round1, scheduled_start=at(3, 1, 11), duration=ten)
    MatchFactory(stage=stage, stage_round=round2, scheduled_start=None)
    MatchFactory(
        stage=stage, stage_round=round2, scheduled_start=at(3, 2, 14), visibility="internal"
    )
    MatchRefereeFactory(referee=mine_ref, match=mine)
    client.force_login(viewer)
    page = client.get(my_matches_url(public_tournament)).content.decode()
    assert "Round schedule" in page
    assert "Mon 1 Mar 09:00 &ndash; 11:10 GMT" in page
    # Round 2 has only an unscheduled published match; the internal one stays hidden.
    assert "Round 2" in page and "to be scheduled" in page
    assert "2027-03-02" not in page


def test_the_referee_pages_are_for_linked_people_only(client_for, client, public_tournament):
    public = TournamentFactory(is_public=True)
    ref = RefereeFactory(tournament=public)
    assign(ref, at(5, 1))
    url = reverse("tournament:referee_matches", kwargs={"slug": public.slug, "pk": ref.pk})
    # Not a public page (core.mixins.PUBLIC_PAGES): the public is sent to sign in, a linked
    # referee opens it.
    response = client.get(url)
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={url}"
    client.force_login(RefereeFactory(tournament=public, person__user=UserFactory()).person.user)
    response = client.get(url)
    assert response.status_code == 200
    assert ref.person.last_name.encode() in response.content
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
    client.logout()
    assert b"My schedule" not in client.get(dashboard).content
    client.force_login(UserFactory())
    assert b"My schedule" not in client.get(dashboard).content


def test_home_shows_the_soonest_match_of_all_tournaments_and_the_count(client):
    user = UserFactory()
    client.force_login(user)
    assert b"Your next match" not in client.get(HOME).content
    ref_a = RefereeFactory(person__user=user)
    assert b"Your next match" not in client.get(HOME).content  # no assignments yet
    ref_b = RefereeFactory(person__user=user)
    assign(ref_a, at(2, 1, hour=9))
    field = FieldFactory(tournament=ref_b.tournament)
    assign(ref_b, at(1, 1, hour=9), field=field)
    html = client.get(HOME).content.decode()
    assert "Your next match" in html
    assert f"Fri 1 Jan 09:00 GMT · {field.short_name}" in html
    assert "Mon 1 Feb" not in html
    assert "2 upcoming matches" in html
